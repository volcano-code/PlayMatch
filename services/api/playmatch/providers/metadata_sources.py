"""Steam-first, multi-source metadata providers.

Steam Store AppDetails is the primary source. RAWG is an optional enrichment source
and is accepted only when its returned store link resolves to the exact Steam AppID.
No title-only match is ever used to attach RAWG metadata to a Steam identity.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Protocol
from urllib.parse import urlparse

import httpx

from playmatch.catalog_import import digest
from playmatch.metadata_observation import MetadataObservation, known_fields, observe_request
from playmatch.providers.cheapshark import ProviderRequestError
from playmatch.schemas import Game

STEAM_APPDETAILS_URL = "https://store.steampowered.com/api/appdetails"
RAWG_BASE_URL = "https://api.rawg.io/api"
MAX_RESPONSE_BYTES = 8_000_000
MAX_APPIDS_PER_BATCH = 10
_STEAM_APP_PATH = re.compile(r"^/app/([1-9][0-9]*)(?:/[a-zA-Z0-9_-]+)?/?$")
_RAWG_SLUG = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,180}$")
_BLOCK_TAGS = {"br", "p", "div", "li", "h1", "h2", "h3", "section"}


class MetadataProvider(Protocol):
    """Common async lookup contract consumed by the leased metadata worker."""

    request_reservation: int

    def set_observer(self, observer: MetadataObservation | None) -> None: ...

    async def lookup_batch(self, appids: list[int]) -> dict[int, dict]: ...


class IGDBMetadataProvider:
    """Adapter that keeps the legacy IGDB client behind the same provider contract."""

    request_reservation = 6

    def __init__(self, client):
        self.client = client
        self._observer: MetadataObservation | None = None

    def set_observer(self, observer: MetadataObservation | None) -> None:
        self._observer = observer
        if hasattr(self.client, "set_observer"):
            self.client.set_observer(observer)

    async def lookup_batch(self, appids: list[int]) -> dict[int, dict]:
        from playmatch.metadata_provider import lookup_batch

        try:
            result = await lookup_batch(self.client, appids)
        except Exception as error:
            if self._observer is not None:
                for _ in appids:
                    self._observer.record(
                        "igdb",
                        outcome="rejected",
                        reason="timeout"
                        if isinstance(error, TimeoutError)
                        else getattr(error, "code", None),
                    )
            raise
        if self._observer is not None:
            for value in result.values():
                self._observer.record(
                    "igdb",
                    outcome="rejected" if value.get("error") else "accepted",
                    reason=value.get("error"),
                    fields=known_fields(value.get("payload", {})),
                )
        return result


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.casefold() in _BLOCK_TAGS:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag.casefold() in _BLOCK_TAGS:
            self.parts.append(" ")

    def handle_data(self, data):
        self.parts.append(data)


def plain_text(value: object, limit: int = 6000) -> str:
    if not isinstance(value, str):
        return ""
    parser = _TextExtractor()
    try:
        parser.feed(value)
        parser.close()
    except (ValueError, AssertionError):
        return ""
    text = " ".join(" ".join(parser.parts).split())
    return html.unescape(text)[:limit].strip()


def _steam_id_from_url(value: object) -> int | None:
    if not isinstance(value, str) or len(value) > 1000 or any(ord(c) <= 32 for c in value):
        return None
    try:
        parsed = urlparse(value)
        match = _STEAM_APP_PATH.fullmatch(parsed.path)
        if (
            parsed.scheme != "https"
            or parsed.hostname != "store.steampowered.com"
            or parsed.username is not None
            or parsed.password is not None
            or parsed.params
            or parsed.query
            or parsed.fragment
            or parsed.port not in {None, 443}
            or not match
        ):
            return None
        appid = int(match.group(1))
        return appid if appid <= 4294967295 else None
    except ValueError:
        return None


def _rawg_store_links(result: dict) -> dict[int, str]:
    """Extract Steam AppIDs from either game-list links or /games/{id}/stores rows."""
    rows = result.get("stores")
    if not isinstance(rows, list):
        rows = result.get("results")
    if not isinstance(rows, list):
        return {}
    found = {}
    for item in rows[:30]:
        if not isinstance(item, dict):
            continue
        store = item.get("store")
        store_name = store.get("name", "") if isinstance(store, dict) else ""
        url = item.get("url")
        appid = _steam_id_from_url(url)
        if appid is not None and (not store_name or str(store_name).casefold() == "steam"):
            found[appid] = url
    return found


def _rawg_store_ids(result: dict) -> set[int]:
    return set(_rawg_store_links(result))


def _labels(record: dict, field: str, key: str, limit: int) -> list[str]:
    rows = record.get(field)
    if not isinstance(rows, list):
        return []
    return [
        item[key].strip()
        for item in rows[:limit]
        if isinstance(item, dict) and isinstance(item.get(key), str) and item[key].strip()
    ]


def _evidence(field: str, label: str, url: str, observed_at: str) -> dict:
    return {"field": field, "label": label, "url": url, "observed_at": observed_at}


def normalize_steam_app(
    raw: dict,
    appid: int,
    observed_at: str,
    *,
    rawg: dict | None = None,
    review_facts: Callable[[dict, int], None] | None = None,
) -> tuple[dict | None, str | None]:
    if (
        not isinstance(raw, dict)
        or type(raw.get("steam_appid")) is not int
        or raw.get("steam_appid") != appid
    ):
        return None, "identity_conflict"
    if str(raw.get("type", "")).casefold() != "game":
        return None, "not_verified_base_game"
    platforms = raw.get("platforms")
    if not isinstance(platforms, dict) or platforms.get("windows") is not True:
        return None, "pc_platform_missing"
    title = raw.get("name")
    if not isinstance(title, str) or not title.strip() or len(title) > 300:
        return None, "invalid_metadata"
    description = (
        plain_text(raw.get("about_the_game"))
        or plain_text(raw.get("detailed_description"))
        or plain_text(raw.get("short_description"))
    )
    if not description:
        return None, "missing_description"

    image_url = raw.get("header_image", "")
    if not isinstance(image_url, str) or len(image_url) > 1000:
        image_url = ""
    if image_url:
        try:
            parsed_image = urlparse(image_url)
            if (
                parsed_image.scheme != "https"
                or not parsed_image.hostname
                or not (
                    parsed_image.hostname.endswith(".steamstatic.com")
                    or parsed_image.hostname.endswith(".steamcontent.com")
                    or parsed_image.hostname == "steamcdn-a.akamaihd.net"
                )
                or parsed_image.username
                or parsed_image.password
            ):
                image_url = ""
        except ValueError:
            image_url = ""

    facts = {
        "steam_store": {
            "appid": appid,
            "type": "game",
            "name": title,
            "description": description,
            "genres": _labels(raw, "genres", "description", 30),
            # Untranslated Steam localization keys are not searchable themes.
            "categories": [
                label
                for label in _labels(raw, "categories", "description", 60)
                if not label.casefold().startswith("#category_")
            ],
            "supported_languages": plain_text(
                raw.get("supported_languages", ""), limit=5000
            ).casefold(),
            "platforms": platforms,
            "image_url": image_url,
        }
    }
    if rawg and rawg.get("_playmatch_verified_steam_appid") == appid:
        rawg_id, slug = rawg.get("id"), rawg.get("slug")
        if (
            type(rawg_id) is int
            and 0 < rawg_id < 10**19
            and isinstance(slug, str)
            and _RAWG_SLUG.fullmatch(slug)
        ):
            facts["rawg"] = {
                "id": rawg_id,
                "slug": slug,
                "steam_url": rawg.get("_playmatch_steam_url"),
                "genres": _labels(rawg, "genres", "name", 30),
                "tags": _labels(rawg, "tags", "name", 60),
            }
    if review_facts is not None:
        try:
            review_facts(facts, appid)
        except ValueError:
            return None, "invalid_metadata"
    value = render_steam_facts(facts, observed_at, review=review_facts is not None)
    if review_facts is not None:
        value["facts"] = facts
    return value, None


def render_steam_facts(facts: dict, observed_at: str, *, review: bool = False) -> dict:
    """Derive payload and provenance from already validated provider facts."""
    steam = facts["steam_store"]
    appid, title = steam["appid"], steam["name"]
    genres, categories = steam["genres"], steam["categories"]
    store_url = f"https://store.steampowered.com/app/{appid}/"
    themes = list(dict.fromkeys([*genres, *categories]))
    evidence = [
        _evidence("metadata", "Steam Store AppDetails 游戏资料", store_url, observed_at),
        _evidence("description", "Steam Store 游戏简介原文清理版", store_url, observed_at),
        _evidence("themes", "Steam Store 类型与商店分类", store_url, observed_at),
        _evidence("platforms", "Steam Store 平台字段显示 Windows", store_url, observed_at),
    ]

    if review and genres:
        evidence.append(_evidence("genres", "Steam Store 游戏类型", store_url, observed_at))
    language_text = steam["supported_languages"]
    chinese = "verified" if "simplified chinese" in language_text else "unknown"
    if chinese == "verified":
        evidence.append(
            _evidence(
                "chinese_support",
                "Steam Store 明确列出简体中文支持；商店语言声明，未独立验证安装包",
                store_url,
                observed_at,
            )
        )

    coop = "unknown"
    category_set = {value.casefold() for value in categories}
    if "online co-op" in category_set:
        coop = "online"
        evidence.append(
            _evidence("coop", "Steam Store 明确列出 Online Co-op", store_url, observed_at)
        )
    elif category_set.intersection({"local co-op", "shared/split screen co-op"}):
        coop = "local"
        evidence.append(
            _evidence("coop", "Steam Store 明确列出本地合作分类", store_url, observed_at)
        )

    horror = "yes" if any(value.casefold() == "horror" for value in genres) else "unknown"
    if horror == "yes":
        evidence.append(
            _evidence("horror", "Steam Store 明确列出 Horror 类型", store_url, observed_at)
        )

    sources = []
    # Keep the source hash compatible with existing worker observations.
    steam_hash = digest({k: v for k, v in steam.items() if k not in {"type", "image_url"}})
    sources.append(
        {
            "provider_id": f"steam-store:{appid}",
            "observed_at": observed_at,
            "content_hash": steam_hash,
        }
    )

    if rawg := facts.get("rawg"):
        rawg_id = rawg["id"]
        rawg_url = f"https://rawg.io/games/{rawg['slug']}"
        rawg_genres, rawg_tags = rawg["genres"], rawg["tags"]
        genres = list(dict.fromkeys([*genres, *rawg_genres]))
        themes = list(dict.fromkeys([*themes, *rawg_genres, *rawg_tags]))
        if horror == "unknown" and any(v.casefold() == "horror" for v in rawg_tags):
            horror = "yes"
            evidence.append(
                _evidence(
                    "horror",
                    "RAWG 精确 Steam 身份匹配记录标注 Horror 标签",
                    rawg_url,
                    observed_at,
                )
            )
        if review and set(rawg_genres).intersection(genres[:30]):
            evidence.append(_evidence("genres", "RAWG 补充游戏类型", rawg_url, observed_at))
        evidence.extend(
            [
                _evidence(
                    "themes",
                    "RAWG 补充类型与标签；已核验 Steam 商店链接身份",
                    rawg_url,
                    observed_at,
                ),
                _evidence(
                    "metadata",
                    "RAWG 补充游戏元数据；已核验 Steam 商店链接身份",
                    rawg_url,
                    observed_at,
                ),
            ]
        )
        sources.append(
            {
                "provider_id": f"rawg:{rawg_id}",
                "observed_at": observed_at,
                "content_hash": digest({"id": rawg_id, "genres": rawg_genres, "tags": rawg_tags}),
            }
        )
    # Preserve the serialized output of existing versioned review bundles.
    details = None
    if not review:
        modes = []
        for mode, flags, label in (
            ("single", {"single-player"}, "单人"),
            ("online", {"online co-op"}, "在线合作"),
            ("local", {"local co-op", "shared/split screen co-op"}, "本地合作"),
        ):
            if category_set.intersection(flags):
                modes.append(mode)
                field = "single_player" if mode == "single" else "coop_" + mode
                evidence.append(
                    _evidence(field, f"Steam Store 功能列有{label}", store_url, observed_at)
                )
        if modes:
            details = {"play_modes": modes}

    payload = Game.model_validate(
        {
            "details": details,
            "id": f"steam-{appid}",
            "steam_app_id": appid,
            "title": title.strip(),
            "title_zh": title.strip(),
            "description": steam["description"],
            "themes": themes[:60],
            "genres": genres[:30],
            "platforms": ["PC"],
            "chinese_support": chinese,
            "coop": coop,
            "horror": horror,
            "image_url": steam["image_url"],
            "store_url": store_url,
            "evidence": evidence,
            "metadata_status": "provider",
            "estimated_hours": None,
        }
    ).model_dump()
    semantic = {
        **payload,
        "evidence": [
            {key: val for key, val in item.items() if key != "observed_at"} for item in evidence
        ],
    }
    return {
        "payload": payload,
        "provider_id": f"steam-store:{appid}",
        "sources": sources,
        "updated_at": int(datetime.fromisoformat(observed_at).timestamp() * 1000),
        "hash": digest(semantic),
        "observed_at": observed_at,
    }


async def _get_metadata_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: dict,
    timeout: float,
    provider: str,
    observer: MetadataObservation | None,
) -> dict:
    """Check status before reading so broken error bodies cannot mask a 429 or 403."""
    with observe_request(observer, provider) as sample:
        try:
            async with client.stream(
                "GET",
                url,
                params=params,
                headers={"Accept": "application/json"},
                timeout=timeout,
                follow_redirects=False,
            ) as response:
                if response.status_code == 429:
                    raise ProviderRequestError("rate_limited")
                if response.status_code in {401, 403}:
                    raise ProviderRequestError("authentication_failed")
                if response.status_code != 200:
                    raise ProviderRequestError("provider_unavailable")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                        raise ProviderRequestError("response_too_large")
                    body.extend(chunk)
            payload = json.loads(body)
        except httpx.TimeoutException:
            # Preserve RAWG's established optional-network failure classification.
            code = "timeout" if provider == "steam_store" else "network_unavailable"
            raise ProviderRequestError(code) from None
        except httpx.HTTPError:
            raise ProviderRequestError("network_unavailable") from None
        except (ValueError, RecursionError):
            sample.outcome = "invalid_json"
            raise ProviderRequestError("invalid_response") from None
        if not isinstance(payload, dict):
            raise ProviderRequestError("invalid_response")
        return payload


class SteamStoreClient:
    """Bounded best-effort client for Steam Store AppDetails (not an official Web API)."""

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        timeout: float = 10.0,
        spacing_seconds: float = 0.5,
    ):
        self.timeout = timeout
        self.spacing_seconds = spacing_seconds
        self._gate = asyncio.Lock()
        self._next_request = 0.0
        self._owned = client is None
        self._client = client or httpx.AsyncClient(
            follow_redirects=False, trust_env=False, timeout=timeout
        )
        self._observer: MetadataObservation | None = None

    def set_observer(self, observer: MetadataObservation | None) -> None:
        self._observer = observer

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        if self._owned:
            await self._client.aclose()

    async def lookup_batch(self, appids: list[int]) -> dict[int, dict]:
        if not isinstance(appids, list) or not 1 <= len(appids) <= MAX_APPIDS_PER_BATCH:
            raise ValueError("Steam Store batch must contain 1..10 AppIDs")
        if any(type(appid) is not int or not 0 < appid <= 4294967295 for appid in appids) or len(
            set(appids)
        ) != len(appids):
            raise ValueError("Invalid Steam AppID batch")
        # A worker batch is a logical unit. AppDetails can reject requests for
        # multiple full records. Abort on the first HTTP error without retrying.
        result = {}
        async with self._gate:
            for appid in appids:
                delay = self._next_request - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
                self._next_request = time.monotonic() + self.spacing_seconds
                result[appid] = await self._lookup(appid)
        return result

    async def _lookup(self, appid: int) -> dict:
        payload = await _get_metadata_json(
            self._client,
            STEAM_APPDETAILS_URL,
            params={"appids": str(appid), "l": "english", "cc": "us"},
            timeout=self.timeout,
            provider="steam_store",
            observer=self._observer,
        )
        entry = payload.get(str(appid))
        if not isinstance(entry, dict) or entry.get("success") is not True:
            return {"error": "unmatched"}
        data = entry.get("data")
        if (
            not isinstance(data, dict)
            or type(data.get("steam_appid")) is not int
            or data.get("steam_appid") != appid
        ):
            return {"error": "identity_conflict"}
        # Do not extend the first item's freshness by the time later requests take.
        return {"data": data, "observed_at": datetime.now(UTC).isoformat()}


class RAWGClient:
    """Optional RAWG metadata supplement; only exact Steam store-link matches are accepted."""

    def __init__(
        self,
        api_key: str,
        client: httpx.AsyncClient | None = None,
        *,
        timeout: float = 8.0,
        spacing_seconds: float = 0.30,
    ):
        self.api_key = api_key.strip()
        self._owned = client is None
        self._client = client or httpx.AsyncClient(follow_redirects=False, trust_env=False)
        self.timeout = timeout
        self.spacing_seconds = spacing_seconds
        self._gate = asyncio.Lock()
        self._next_request = 0.0
        self._observer: MetadataObservation | None = None
        # Batch lookups are serial; retain only a fixed classification for the
        # caller while preserving the public dict-or-None lookup contract.
        self.last_rejection_reason: str | None = None

    def set_observer(self, observer: MetadataObservation | None) -> None:
        self._observer = observer

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        if self._owned:
            await self._client.aclose()

    async def _get(self, path: str, params: dict) -> dict:
        async with self._gate:
            delay = max(0.0, self._next_request - time.monotonic())
            if delay:
                await asyncio.sleep(delay)
            self._next_request = time.monotonic() + self.spacing_seconds
        return await _get_metadata_json(
            self._client,
            f"{RAWG_BASE_URL}{path}",
            params={**params, "key": self.api_key},
            timeout=self.timeout,
            provider="rawg",
            observer=self._observer,
        )

    async def lookup_by_steam_id(self, appid: int, title: str) -> dict | None:
        self.last_rejection_reason = None
        if not self.configured:
            self.last_rejection_reason = "not_configured"
            return None
        search = await self._get(
            "/games",
            {"search": title[:120], "search_exact": "true", "page_size": 10},
        )
        rows = search.get("results")
        if not isinstance(rows, list):
            self.last_rejection_reason = "invalid_response"
            return None
        matches = []
        # The RAWG games list does not guarantee store links in its summary objects.
        # Resolve store links through the documented /games/{id}/stores endpoint.
        for row in rows[:3]:
            if not isinstance(row, dict):
                continue
            rawg_id = row.get("id")
            if type(rawg_id) is not int or not 0 < rawg_id < 10**19:
                continue
            stores = await self._get(f"/games/{rawg_id}/stores", {"page_size": 20})
            links = _rawg_store_links(stores)
            if set(links) == {appid}:
                matches.append((rawg_id, links[appid]))
            elif appid in links:
                self.last_rejection_reason = "ambiguous_mapping"
                return None
        if len(matches) != 1:
            self.last_rejection_reason = "ambiguous_mapping" if matches else "unmatched"
            return None
        rawg_id, steam_url = matches[0]
        detail = await self._get(f"/games/{rawg_id}", {})
        if type(detail.get("id")) is not int or detail["id"] != rawg_id:
            self.last_rejection_reason = "identity_conflict"
            return None
        detail["_playmatch_verified_steam_appid"] = appid
        detail["_playmatch_steam_url"] = steam_url
        return detail


class SteamRawgMetadataProvider:
    """Steam Store primary + optional RAWG supplement behind one provider contract."""

    def __init__(
        self,
        *,
        rawg_api_key: str = "",
        steam_client: SteamStoreClient | None = None,
        rawg_client: RAWGClient | None = None,
        review_facts: Callable[[dict, int], None] | None = None,
    ):
        self.review_facts = review_facts
        self.steam = steam_client or SteamStoreClient()
        self.rawg = rawg_client or (RAWGClient(rawg_api_key) if rawg_api_key else None)
        self._owns_steam = steam_client is None
        self._owns_rawg = rawg_client is None and self.rawg is not None
        # Per AppID: one Steam request, plus up to one search, three store
        # lookups and a detail request when RAWG is enabled.
        self.request_units_per_app = 6 if self.rawg and self.rawg.configured else 1
        self.request_reservation = MAX_APPIDS_PER_BATCH * self.request_units_per_app
        self._observer: MetadataObservation | None = None

    def set_observer(self, observer: MetadataObservation | None) -> None:
        self._observer = observer
        for client in (self.steam, self.rawg):
            if hasattr(client, "set_observer"):
                client.set_observer(observer)

    def _record(self, provider, *, outcome, reason=None, fields=()):
        if self._observer is not None:
            self._observer.record(provider, outcome=outcome, reason=reason, fields=fields)

    def _skip_rawg(self):
        if self.rawg is not None and self.rawg.configured:
            self._record("rawg", outcome="skipped", reason="primary_rejected")

    async def __aenter__(self):
        if self._owns_steam:
            await self.steam.__aenter__()
        if self._owns_rawg:
            await self.rawg.__aenter__()
        return self

    async def __aexit__(self, *_):
        if self._owns_steam:
            await self.steam.__aexit__()
        if self._owns_rawg:
            await self.rawg.__aexit__()

    async def lookup_batch(self, appids: list[int]) -> dict[int, dict]:
        try:
            steam_results = await self.steam.lookup_batch(appids)
        except Exception as error:
            for _ in appids:
                self._record(
                    "steam_store",
                    outcome="rejected",
                    reason="timeout"
                    if isinstance(error, TimeoutError)
                    else getattr(error, "code", None),
                )
                self._skip_rawg()
            raise
        output = {}
        for appid in appids:
            entry = steam_results[appid]
            if entry.get("error"):
                self._record("steam_store", outcome="rejected", reason=entry["error"])
                self._skip_rawg()
                output[appid] = entry
                continue
            data = entry["data"]
            observed_at = entry.get("observed_at") or datetime.now(UTC).isoformat()
            # Count Steam's own fields before an optional supplement can add any.
            primary, primary_error = normalize_steam_app(
                data, appid, observed_at, review_facts=self.review_facts
            )
            self._record(
                "steam_store",
                outcome="rejected" if primary_error else "accepted",
                reason=primary_error,
                fields=known_fields(primary["payload"]) if primary else (),
            )
            if primary_error:
                self._skip_rawg()
                output[appid] = {"error": primary_error}
                continue
            supplement = None
            supplement_error = None
            if self.rawg and self.rawg.configured:
                try:
                    supplement = await self.rawg.lookup_by_steam_id(
                        appid, str(data.get("name", ""))
                    )
                except ProviderRequestError as error:
                    # RAWG is optional: preserve a valid Steam record when the supplement is unavailable.
                    supplement_error = error.code
            value = primary
            if supplement is not None:
                enriched, supplement_error = normalize_steam_app(
                    data, appid, observed_at, rawg=supplement, review_facts=self.review_facts
                )
                if enriched is not None:
                    value = enriched
            if self.rawg and self.rawg.configured:
                if supplement_error:
                    self._record("rawg", outcome="rejected", reason=supplement_error)
                elif supplement is None:
                    self._record(
                        "rawg",
                        outcome="rejected",
                        reason=getattr(self.rawg, "last_rejection_reason", None) or "unmatched",
                    )
                elif not any(s["provider_id"].startswith("rawg:") for s in value["sources"]):
                    self._record("rawg", outcome="rejected", reason="invalid_metadata")
                else:
                    # RAWG contributes taxonomy only. It never supplies Steam's
                    # description/platform/language/co-op facts in this adapter.
                    rawg_genres = _rawg_names(supplement, "genres", 30)
                    rawg_tags = _rawg_names(supplement, "tags", 60)
                    fields = set()
                    if rawg_genres.intersection(value["payload"]["genres"]):
                        fields.add("genres")
                    if (rawg_genres | rawg_tags).intersection(value["payload"]["themes"]):
                        fields.add("themes")
                    if primary["payload"]["horror"] == "unknown" and any(
                        tag.casefold() == "horror" for tag in rawg_tags
                    ):
                        fields.add("horror")
                    self._record("rawg", outcome="accepted", fields=fields)
            elif self.rawg is not None:
                self._record("rawg", outcome="skipped", reason="not_configured")
            output[appid] = value
        return output


def _rawg_names(record: dict, key: str, limit: int) -> set[str]:
    return set(_labels(record, key, "name", limit))
