"""Browser-only provider fixture; never selected by production entrypoints.

No fake price HTTP endpoint is exposed. Only this test launcher injects a provider
implementation; an explicit flag and the disposable e2e database are required.
"""

import os
import secrets
from datetime import UTC, datetime

if (
    os.getenv("PLAYMATCH_E2E_FIXTURES") != "1"
    or os.getenv("DATABASE_URL") != "sqlite:///./.state/e2e.db"
):
    raise RuntimeError("This launcher requires explicit disposable browser-test configuration")

# The isolated browser launcher never reads operator mail settings or sends mail.
os.environ.update(
    PLAYMATCH_ENV="local",
    PLAYMATCH_PROXY_SECRET="",
    ACCOUNT_EMAIL_ENABLED="true",
    STEAM_CN_PRICES_ENABLED="true",
    SMTP_PORT="465",
    SMTP_SECURITY="ssl",
    ACCOUNT_CODE_SECRET=secrets.token_hex(32),
    SMTP_HOST="smtp.invalid",
    SMTP_FROM="tests@example.invalid",
    SMTP_USERNAME="browser-fixture",
    SMTP_PASSWORD=secrets.token_hex(24),
)

from fastapi import HTTPException, Request  # noqa: E402
from playmatch.config import Settings  # noqa: E402
from playmatch.main import create_app  # noqa: E402
from playmatch.providers.cheapshark import CheapSharkClient  # noqa: E402
from playmatch.providers.steam_prices import SteamPriceClient  # noqa: E402

_mailbox = {}


def capture_code(settings, recipient, purpose, code):
    _mailbox[(recipient, purpose)] = code


app = create_app(Settings(_env_file=None))
app.state.account_sender = capture_code


@app.post("/__e2e/account-code", include_in_schema=False)
def read_synthetic_code(body: dict[str, str], request: Request):
    if not request.client or request.client.host != "127.0.0.1":
        raise HTTPException(404)
    code = _mailbox.pop((body.get("email", "").lower(), body.get("purpose")), None)
    if not code:
        raise HTTPException(404)
    return {"code": code}


async def fixture_offers(self, steam_app_id: int, country: str = "US"):
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    assert country == "US"
    return {
        "supported": True,
        "country": "US",
        "currency": "USD",
        "status": "partial",
        "best_offer_id": None,
        "fetched_at": now,
        "notices": ["合成报价，仅供端到端测试，不是真实优惠。"],
        "offers": [
            {
                "id": "e2e-synthetic-quote",
                "store": "Synthetic E2E Store",
                "price_minor": 799,
                "regular_price_minor": 1999,
                "currency": "USD",
                "country": "US",
                "fetched_at": now,
                "source_updated_at": None,
                "url": "https://www.cheapshark.com/redirect?dealID=e2e-synthetic",
                "edition": "unknown",
                "activation_status": "unknown",
                "eligible_for_best": False,
                "provider": "cheapshark",
            }
        ],
    }


async def fixture_cn_offers(self, steam_app_id: int, country: str = "CN"):
    assert country == "CN"
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    return {
        "supported": True,
        "country": "CN",
        "currency": "CNY",
        "status": "partial",
        "best_offer_id": None,
        "fetched_at": now,
        "notices": ["合成报价，仅供端到端测试，不是真实优惠。"],
        "offers": [
            {
                "id": f"e2e-synthetic-cn-{steam_app_id}",
                "store": "Steam",
                "price_minor": 2688,
                "regular_price_minor": 3888,
                "currency": "CNY",
                "country": "CN",
                "fetched_at": now,
                "source_updated_at": None,
                "url": f"https://store.steampowered.com/app/{steam_app_id}/?cc=cn",
                "edition": "合成测试游戏",
                "edition_scope": "app",
                "package_id": None,
                "activation_status": "unknown",
                "eligible_for_best": False,
                "provider": "steam_store",
            }
        ],
    }


CheapSharkClient.get_offers = fixture_offers
SteamPriceClient.get_offers = fixture_cn_offers
