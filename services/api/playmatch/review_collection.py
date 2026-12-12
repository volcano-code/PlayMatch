"""One bounded provider batch and offline verification of its projected source facts."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Annotated, Literal

import httpx
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from playmatch.catalog_import import digest
from playmatch.metadata_http import audit_hooks
from playmatch.metadata_observation import REASON_CODES, MetadataObservation, reason_code
from playmatch.providers.cheapshark import ProviderRequestError
from playmatch.providers.metadata_sources import (
    _RAWG_SLUG,
    MAX_APPIDS_PER_BATCH,
    RAWGClient,
    SteamRawgMetadataProvider,
    SteamStoreClient,
    _steam_id_from_url,
    render_steam_facts,
)

# No request metadata, credential-bearing URLs or control characters in projections.
_CREDENTIAL = re.compile(
    r"https?://\S+\?\S|(?:token|api[_-]?key|key|password|secret)\s*=|bearer\s+\S+",
    re.I,
)
_IMAGE = re.compile(
    r"https://(?:(?:[a-z0-9-]+\.)+(?:steamstatic|steamcontent)\.com|steamcdn-a\.akamaihd\.net)"
    r"/(?:store_item_assets/)?steam/apps/([1-9][0-9]*)/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+\.(?:jpg|png|webp)"
)


def _safe_text(value: str) -> str:
    if _CREDENTIAL.search(value) or any(not c.isprintable() and c != "\xa0" for c in value):
        raise ValueError("invalid_metadata")
    return value


Text = Annotated[str, AfterValidator(_safe_text)]
Label = Annotated[Text, Field(min_length=1, max_length=100)]
AppID = Annotated[int, Field(gt=0, le=4294967295)]


class _SteamFacts(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    appid: AppID
    type: Literal["game"]
    name: Text = Field(min_length=1, max_length=300)
    description: Text = Field(min_length=1, max_length=6000)
    platforms: dict[Literal["windows", "linux", "mac"], bool]
    genres: list[Label] = Field(max_length=30)
    categories: list[Label] = Field(max_length=60)
    supported_languages: Text = Field(max_length=5000)
    image_url: str = Field(max_length=1000)


class _RawgFacts(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    id: int = Field(gt=0, lt=10**19)
    slug: Text = Field(pattern=_RAWG_SLUG)
    steam_url: str = Field(max_length=1000)
    genres: list[Label] = Field(max_length=30)
    tags: list[Label] = Field(max_length=60)


def _valid_appid(value: object) -> bool:
    return type(value) is int and 0 < value <= 4294967295


def _valid_image(url: str, appid: int) -> bool:
    match = _IMAGE.fullmatch(url)
    return bool(match and match[1] == str(appid))


def _validate_facts(facts: dict, appid: int) -> None:
    if not isinstance(facts, dict) or set(facts) - {"steam_store", "rawg"}:
        raise ValueError
    steam = _SteamFacts.model_validate(facts["steam_store"])
    if (
        steam.appid != appid
        or steam.platforms.get("windows") is not True
        or not steam.name.strip()
        or not steam.description.strip()
        or steam.supported_languages != steam.supported_languages.casefold()
        or (steam.image_url and not _valid_image(steam.image_url, appid))
    ):
        raise ValueError
    labels = [*steam.genres, *steam.categories]
    if "rawg" in facts:
        rawg = _RawgFacts.model_validate(facts["rawg"])
        if _steam_id_from_url(rawg.steam_url) != appid:
            raise ValueError
        labels.extend([*rawg.genres, *rawg.tags])
    if any(label != label.strip() for label in labels):
        raise ValueError


def _verify(item: dict) -> None:
    appid = item["appid"]
    if not _valid_appid(appid):
        raise ValueError
    if set(item) == {"appid", "error"} and item["error"] in REASON_CODES:
        return
    if set(item) != {"appid", "payload", "sources", "observed_at", "facts"}:
        raise ValueError
    stamp = item["observed_at"]
    observed = datetime.fromisoformat(stamp)
    if observed.tzinfo != UTC or observed.isoformat() != stamp:
        raise ValueError
    facts = item["facts"]
    _validate_facts(facts, appid)
    # Compare canonical JSON, not dict equality (True == 1 in Python). No extra
    # payload, evidence or source fields, even if the outer digest was recomputed.
    expected = render_steam_facts(facts, stamp, review=True)
    for key in ("payload", "sources"):
        if digest(item[key]) != digest(expected[key]):
            raise ValueError


def validate_item(item: dict) -> None:
    """Recompute every asserted game field, evidence URL and source hash offline."""
    try:
        _verify(item)
    except (ValueError, TypeError, KeyError, IndexError, OverflowError):
        raise ValueError("invalid_metadata") from None


def _fixture_transport(fixture: dict) -> httpx.MockTransport:
    if (
        not isinstance(fixture, dict)
        or "steam_store" not in fixture
        or set(fixture) - {"steam_store", "rawg"}
        or not isinstance(fixture.get("rawg", {}), dict)
    ):
        raise ValueError("invalid_fixture")

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host == "store.steampowered.com":
            body = fixture["steam_store"]
            if isinstance(body, dict):
                key = request.url.params["appids"]
                body = {key: body[key]} if key in body else {}
        elif request.url.host == "api.rawg.io":
            body = fixture["rawg"].get(request.url.path.removeprefix("/api"), 404)
        else:
            raise ValueError("invalid_fixture")
        if type(body) is int and 400 <= body <= 599:
            return httpx.Response(body)
        return httpx.Response(200, json=body)

    return httpx.MockTransport(respond)


async def collect_batch(
    appids: list[int],
    *,
    fixture: dict | None,
    rawg_key: str = "",
    attempts: list[dict] | None = None,
) -> tuple[list[dict], dict]:
    """Use the worker's provider and observer without touching leases, quotas or SQL."""
    if (
        not isinstance(appids, list)
        or not 1 <= len(appids) <= MAX_APPIDS_PER_BATCH
        or not all(_valid_appid(appid) for appid in appids)
        or len(set(appids)) != len(appids)
    ):
        raise ValueError("invalid_appids")
    transport = None
    if fixture is not None:
        transport = _fixture_transport(fixture)
        rawg_key = "synthetic" if "rawg" in fixture else ""

    def prepare(facts: dict, appid: int) -> None:
        # Steam CDN cache parameters are unnecessary for review or publication.
        steam = facts["steam_store"]
        image = steam["image_url"].partition("?")[0]
        steam["image_url"] = image if _valid_image(image, appid) else ""
        _validate_facts(facts, appid)
        if (
            fixture is None
            and rawg_key.strip()
            and rawg_key.strip() in json.dumps(facts, ensure_ascii=False)
        ):
            raise ValueError("invalid_metadata")

    observation = MetadataObservation()
    async with httpx.AsyncClient(
        transport=transport,
        trust_env=False,
        follow_redirects=False,
        event_hooks=audit_hooks(attempts) if attempts is not None else None,
        headers={"Accept-Encoding": "identity"},
    ) as http:
        rawg = RAWGClient(rawg_key, http, spacing_seconds=0 if fixture is not None else 0.3)
        provider = SteamRawgMetadataProvider(
            steam_client=SteamStoreClient(http, spacing_seconds=0 if fixture is not None else 0.5),
            rawg_client=rawg if rawg.configured else None,
            review_facts=prepare,
        )
        provider.set_observer(observation)
        try:
            results = await provider.lookup_batch(appids)
        except ProviderRequestError as exc:
            results = {appid: {"error": reason_code(exc.code)} for appid in appids}
        finally:
            provider.set_observer(None)
    items = []
    for appid in appids:
        entry = results[appid]
        if "error" in entry:
            item = {"appid": appid, "error": reason_code(entry["error"])}
        else:
            item = {
                "appid": appid,
                **{k: entry[k] for k in ("payload", "sources", "observed_at", "facts")},
            }
        validate_item(item)
        items.append(item)
    return items, observation.snapshot()
