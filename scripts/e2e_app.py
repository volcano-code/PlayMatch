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
    if country != "US":
        return {
            "supported": False,
            "country": country,
            "currency": None,
            "offers": [],
            "best_offer_id": None,
            "fetched_at": None,
            "status": "unsupported",
            "notices": ["国区价格暂未接入；浏览器测试不会请求真实价格源。"],
        }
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


CheapSharkClient.get_offers = fixture_offers
