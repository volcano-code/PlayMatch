"""One user-triggered Steam Store CN price observation, never an activation check."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from threading import Lock
from time import monotonic
from typing import Any

import httpx

from playmatch.providers.cheapshark import ProviderRequestError, parse_retry_after
from playmatch.providers.steam_catalog import MAX_APPID

URL = "https://store.steampowered.com/api/appdetails"
MAX_RESPONSE_BYTES = 1_000_000
# API handlers and recommendation workers may use different threads and event loops.
_retry_lock = Lock()
_retry_at = 0.0


def _valid_id(value: object) -> bool:
    return type(value) is int and 0 < value <= MAX_APPID


def _package_id(data: dict, title: str, price: int) -> int | None:
    """Require a single matching purchase option. Price equality alone proves nothing."""
    packages, groups = data.get("packages"), data.get("package_groups")
    if not isinstance(packages, list) or len(packages) != 1 or not _valid_id(packages[0]):
        return None
    if not isinstance(groups, list) or len(groups) != 1 or not isinstance(groups[0], dict):
        return None
    group = groups[0]
    recurring = group.get("is_recurring_subscription")
    if group.get("name") != "default" or (recurring is not False and recurring != "false"):
        return None
    subs = group.get("subs")
    if not isinstance(subs, list) or len(subs) != 1 or not isinstance(subs[0], dict):
        return None
    sub = subs[0]
    amount = sub.get("price_in_cents_with_discount")
    # Match the entire label to distinguish "Game - Deluxe" from "Game".
    # The formatted text is never parsed as money.
    formatted = data["price_overview"].get("final_formatted")
    if (
        not _valid_id(sub.get("packageid"))
        or sub["packageid"] != packages[0]
        or type(amount) is not int
        or amount != price
        or not _matches_region(sub)
        or sub.get("currency", "CNY") != "CNY"
        or not isinstance(formatted, str)
        or not formatted.strip()
        or sub.get("option_text") != f"{title} - {formatted}"
        or sub.get("option_description")
        or sub.get("is_free_license", False) is not False
        or sub.get("can_get_free_license", "0") != "0"
    ):
        return None
    return packages[0]


def _matches_region(item: dict) -> bool:
    return item.get("country", "CN") == "CN" and item.get("cc", "cn") in ("cn", "CN")


def _observation(payload: object, app_id: int) -> dict | None:
    if not isinstance(payload, dict) or len(payload) != 1:
        return None
    entry = payload.get(str(app_id))
    if not isinstance(entry, dict) or entry.get("success") is not True:
        return None
    data = entry.get("data")
    if (
        not isinstance(data, dict)
        or type(data.get("steam_appid")) is not int
        or data["steam_appid"] != app_id
        or data.get("type") != "game"
        or "fullgame" in data
        or data.get("is_free") is not False
        or not _matches_region(data)
    ):
        return None
    title = data.get("name")
    overview = data.get("price_overview")
    if (
        not isinstance(title, str)
        or not title.isprintable()
        or not 1 <= len(title.strip()) <= 1024
        or not isinstance(overview, dict)
        or overview.get("currency") != "CNY"
        or not _matches_region(overview)
    ):
        return None
    initial, final = overview.get("initial"), overview.get("final")
    discount = overview.get("discount_percent")
    if (
        type(initial) is not int
        or type(final) is not int
        or not 0 < initial <= 100_000_000
        or not 0 <= final <= initial
        or (final == 0 and (type(discount) is not int or discount != 100))
    ):
        return None
    title = title.strip()
    package = _package_id(data, title, final)
    scope = "package" if package else "app"
    return {
        "id": f"steam_store:CN:{scope}:{package or app_id}",
        "provider": "steam_store",
        "store": "Steam",
        "country": "CN",
        "currency": "CNY",
        "price_minor": final,
        "regular_price_minor": initial,
        "url": f"https://store.steampowered.com/app/{app_id}/?cc=cn",
        "fetched_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "source_updated_at": None,
        "edition": title,
        "edition_scope": scope,
        "package_id": package,
        "activation_status": "unknown",
        "eligible_for_best": False,
    }


def _result(country: str, notice: str, offer: dict | None = None) -> dict[str, Any]:
    supported = country == "CN"
    return {
        "supported": supported,
        "country": country,
        "currency": "CNY" if supported else None,
        "offers": [offer] if offer else [],
        "best_offer_id": None,
        "fetched_at": offer["fetched_at"] if offer else None,
        "status": "partial" if offer else "unavailable" if supported else "unsupported",
        "notices": [notice],
    }


class SteamPriceClient:
    def __init__(self, client: httpx.AsyncClient | None = None, *, timeout: float = 4.0) -> None:
        self._owned = client is None
        self._client = client or httpx.AsyncClient(follow_redirects=False, trust_env=False)
        self.timeout = max(0.1, min(timeout, 15.0))

    async def __aenter__(self) -> SteamPriceClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owned:
            await self._client.aclose()

    @property
    def rate_limited(self) -> bool:
        with _retry_lock:
            return monotonic() < _retry_at

    async def _request(self, app_id: int) -> Any:
        global _retry_at
        if self.rate_limited:
            raise ProviderRequestError("rate_limited")
        params = {
            "appids": str(app_id),
            "cc": "cn",
            "l": "schinese",
            "filters": "basic,price_overview,packages,package_groups",
        }
        async with self._client.stream(
            "GET",
            URL,
            params=params,
            timeout=self.timeout,
            follow_redirects=False,
            headers={
                "User-Agent": "PlayMatch/0.9 (user-triggered regional price lookup)",
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            },
        ) as response:
            if response.status_code == 429:
                delay = parse_retry_after(response.headers.get("Retry-After"))
                with _retry_lock:
                    _retry_at = max(
                        _retry_at, monotonic() + max(1, delay if delay is not None else 60)
                    )
                raise ProviderRequestError("rate_limited")
            if response.status_code != 200:
                raise ProviderRequestError("unavailable")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                    raise ProviderRequestError("response_too_large")
                body.extend(chunk)
        return json.loads(body)

    async def get_offers(self, steam_app_id: int, country: str = "CN") -> dict[str, Any]:
        country = country.strip().upper()
        if country != "CN":
            return _result(country, "此报价来源仅查询 Steam 商店中国区人民币价格。")
        if not _valid_id(steam_app_id):
            return _result(country, "无效的 Steam 游戏标识。")
        unavailable = "暂时无法获取 Steam 商店中国区的人民币报价，请稍后再试。"
        try:
            async with asyncio.timeout(self.timeout):
                payload = await self._request(steam_app_id)
        except ProviderRequestError as exc:
            if exc.code == "rate_limited":
                return _result(country, "Steam 商店正在限流，已暂停查询，请稍后再试。")
            return _result(country, unavailable)
        except (TimeoutError, httpx.TimeoutException):
            return _result(country, "Steam 商店查询超时，请稍后再试。")
        except (httpx.HTTPError, ValueError, RecursionError):
            return _result(country, unavailable)
        offer = _observation(payload, steam_app_id)
        if offer is None:
            return _result(country, "未找到可核对的人民币标价，无法据此判断游戏是否免费或已下架。")
        return _result(
            country,
            "Steam 商店中国区标价仅供参考。请在商店确认版本、账号地区、激活资格和结算价。",
            offer,
        )
