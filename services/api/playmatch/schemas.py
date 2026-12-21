import re
from datetime import date, datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from playmatch.account_mail import valid_mailbox


class Evidence(BaseModel):
    label: str
    url: str
    field: str
    observed_at: str | None = None


class GameDetails(BaseModel):
    """Explicit entry-level facts, with a separate set of known sizes per co-op mode."""

    model_config = ConfigDict(extra="forbid", strict=True)
    developers: list[str] = Field(default_factory=list, max_length=32)
    publishers: list[str] = Field(default_factory=list, max_length=32)
    release_date: str | None = None
    play_modes: list[Literal["single", "online", "local"]] = Field(default_factory=list)
    party_sizes: dict[Literal["online", "local"], list[int]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_details(self) -> Self:
        if (
            self.release_date is not None
            and date.fromisoformat(self.release_date).isoformat() != self.release_date
        ):
            raise ValueError("Release date must use YYYY-MM-DD")
        if any(
            not s.strip() or not s.isprintable() or len(s) > 300
            for s in [*self.developers, *self.publishers]
        ):
            raise ValueError("Invalid developer or publisher")
        if len(set(self.play_modes)) != len(self.play_modes):
            raise ValueError("Repeated play mode")
        for mode, sizes in self.party_sizes.items():
            if (
                mode not in self.play_modes
                or not sizes
                or sizes != sorted(set(sizes))
                or not 2 <= sizes[0] <= sizes[-1] <= 64
            ):
                raise ValueError("Invalid supported party sizes")
        return self


class Game(BaseModel):
    id: str
    steam_app_id: int
    title: str
    title_zh: str
    aliases: list[str] = Field(default_factory=list, max_length=20)
    description: str
    themes: list[str]
    genres: list[str]
    platforms: list[str]
    chinese_support: Literal["verified", "unknown", "unsupported"]
    coop: Literal["online", "local", "none", "unknown"]
    horror: Literal["yes", "no", "unknown"]
    image_url: str
    store_url: str
    evidence: list[Evidence]
    metadata_status: Literal["curated", "provider"]
    estimated_hours: float | None = None
    # Preserve the exact payload of existing signed-off review bundles and frozen evals.
    details: GameDetails | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def mode_evidence(self) -> Self:
        fields = {item.field for item in self.evidence}
        structured = fields & {"coop_online", "coop_local", "players_online", "players_local"}
        if self.details is None:
            if structured:
                raise ValueError("Mode evidence requires details")
            return self
        modes = self.details.play_modes
        if self.coop == "none" and {"online", "local"}.intersection(modes):
            raise ValueError("Conflicting play modes")
        if self.coop in {"local", "online"} and self.coop not in modes:
            raise ValueError("Legacy cooperative mode missing from details")
        required = {"single_player" if mode == "single" else "coop_" + mode for mode in modes}
        required.update("players_" + mode for mode in self.details.party_sizes)
        if (structured | (fields & {"single_player"})) - required:
            raise ValueError("Mode evidence without matching details")
        for item in self.evidence:
            if item.field in required and item.url.startswith("https://") and item.observed_at:
                if datetime.fromisoformat(item.observed_at).tzinfo is not None:
                    required.remove(item.field)
        if required:
            raise ValueError("Missing dated play-mode evidence")
        return self

    @field_validator("aliases")
    @classmethod
    def bounded_aliases(cls, values: list[str]) -> list[str]:
        if any(not value.strip() or len(value) > 80 or not value.isprintable() for value in values):
            raise ValueError("Aliases must be 1..80 printable characters")
        return list(dict.fromkeys(value.strip() for value in values))


class CatalogCoverage(BaseModel):
    total_games: int
    source_linked_games: int
    description_observed: int
    chinese_interface_verified: int
    online_coop_verified: int
    local_coop_verified: int
    single_player_verified: int
    party_size_verified: int
    horror_unknown: int
    with_aliases: int
    automatic_sync: bool
    notes: list[str]


class GameList(BaseModel):
    items: list[Game]
    total: int


PriceCountry = Literal["US", "CN"]
PriceCurrency = Literal["USD", "CNY"]
PriceProvider = Literal["cheapshark", "steam_store"]
PRICE_MARKETS = {"US": ("USD", "cheapshark"), "CN": ("CNY", "steam_store")}


class PriceRegion(BaseModel):
    currency: PriceCurrency
    provider: PriceProvider
    enabled: bool


class Offer(BaseModel):
    model_config = ConfigDict(strict=True)

    id: str = Field(min_length=1)
    store: str = Field(min_length=1)
    price_minor: int = Field(ge=0, le=100_000_000)
    regular_price_minor: int = Field(ge=0, le=100_000_000)
    currency: PriceCurrency
    url: str
    country: PriceCountry
    fetched_at: str
    source_updated_at: str | None = None
    edition: str = Field(min_length=1)
    edition_scope: Literal["listing", "app", "package"] = "listing"
    package_id: int | None = Field(default=None, gt=0)
    activation_status: Literal["unknown", "verified", "unsupported"]
    eligible_for_best: bool
    provider: PriceProvider

    @model_validator(mode="after")
    def validate_offer(self) -> Self:
        if PRICE_MARKETS[self.country] != (self.currency, self.provider):
            raise ValueError("Inconsistent price market")
        if self.price_minor > self.regular_price_minor:
            raise ValueError("Price exceeds regular price")
        if (self.edition_scope == "package") != (self.package_id is not None):
            raise ValueError("Inconsistent package evidence")
        if (self.country == "US") != (self.edition_scope == "listing"):
            raise ValueError("Inconsistent listing scope")
        if self.eligible_for_best and self.activation_status != "verified":
            raise ValueError("Unverified offer cannot qualify")
        if self.country == "CN" and (
            self.store != "Steam"
            or self.activation_status != "unknown"
            or self.source_updated_at is not None
            or self.regular_price_minor == 0
        ):
            raise ValueError("Unsupported Steam evidence")
        if datetime.fromisoformat(self.fetched_at).tzinfo is None:
            raise ValueError("Observation must include a timezone")
        return self


class OfferResponse(BaseModel):
    model_config = ConfigDict(strict=True)

    game_id: str
    steam_app_id: int = Field(gt=0)
    provider: PriceProvider
    supported: bool
    country: PriceCountry
    currency: PriceCurrency | None
    offers: list[Offer]
    best_offer_id: str | None
    fetched_at: str | None
    status: Literal["ok", "partial", "unsupported", "unavailable"]
    notices: list[str]
    alert_evaluation: Literal[
        "not_requested",
        "disabled",
        "above_target",
        "queued",
        "already_triggered",
        "unavailable",
        "unsupported",
        "stale",
        "no_qualifying_offers",
        "save_failed",
    ] = "not_requested"

    @model_validator(mode="after")
    def validate_market(self) -> Self:
        currency, provider = PRICE_MARKETS[self.country]
        if self.provider != provider or self.currency != (currency if self.supported else None):
            raise ValueError("Unexpected price source or currency")
        if self.supported == (self.status == "unsupported"):
            raise ValueError("Inconsistent region support")
        if self.offers and (self.status not in {"ok", "partial"} or not self.fetched_at):
            raise ValueError("Invalid observation status")
        if any(o.country != self.country for o in self.offers):
            raise ValueError("Mixed price markets")
        if self.best_offer_id is not None and not any(
            o.eligible_for_best and o.id == self.best_offer_id for o in self.offers
        ):
            raise ValueError("No eligible matching offer")
        if self.country == "CN" and self.offers:
            offer = self.offers[0]
            if (
                len(self.offers) != 1
                or self.status != "partial"
                or offer.fetched_at != self.fetched_at
                or offer.url != f"https://store.steampowered.com/app/{self.steam_app_id}/?cc=cn"
            ):
                raise ValueError("Invalid regional observation")
        return self

    @classmethod
    def from_provider(cls, *, raw: dict, game_id: str, steam_app_id: int, country: str) -> Self:
        """Bind the normalized response to the request, including empty results."""
        if country not in PRICE_MARKETS or not isinstance(raw, dict):
            raise ValueError("Invalid price query or response")
        identity = {
            "game_id": game_id,
            "steam_app_id": steam_app_id,
            "provider": PRICE_MARKETS[country][1],
        }
        if raw.get("country") != country or any(
            key in raw and raw[key] != value for key, value in identity.items()
        ):
            raise ValueError("Price response belongs to another request")
        if "alert_evaluation" in raw:
            raise ValueError("Providers cannot evaluate alerts")
        return cls.model_validate({**identity, **raw})


class Recommendation(BaseModel):
    game: Game
    reasons: list[str]
    tradeoffs: list[str]
    score: float
    evidence_ids: list[str]


class RunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parent_run_id: str | None = Field(
        default=None, pattern=r"^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$"
    )
    release_player_count: bool = Field(default=False, strict=True)
    rerank: bool = Field(default=False, strict=True)
    personalize: bool = Field(default=False, strict=True)
    query: str = Field(min_length=2, max_length=2000)
    country: Literal["US", "CN"] = "US"
    budget_minor: int | None = Field(default=None, ge=0, le=1_000_000)
    exclude_owned: bool = True

    @field_validator("query")
    @classmethod
    def normalize_query(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 2:
            raise ValueError("请至少输入两个字符描述想玩的游戏")
        return value

    @model_validator(mode="after")
    def valid_followup(self):
        if self.parent_run_id and len(self.query) > 300:
            raise ValueError("补充条件最多 300 个字符")
        if self.release_player_count and not self.parent_run_id:
            raise ValueError("需要指定上一次推荐")
        return self


class RunCreated(BaseModel):
    id: str
    status: str
    access_token: str | None


class Run(BaseModel):
    id: str
    status: Literal["queued", "running", "completed", "partial", "failed", "cancelled"]
    query: str
    intent: dict
    results: list[Recommendation]
    warnings: list[str]
    mode: Literal["rules", "llm"]
    created_at: str
    completed_at: str | None
    attempt_count: int = 0
    last_checkpoint: str | None = None


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=10, max_length=128, repr=False)

    @field_validator("email")
    @classmethod
    def email_is_valid(cls, value: str) -> str:
        value = value.strip().casefold()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            raise ValueError("请输入有效邮箱地址")
        return value


class MailAddress(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=254)

    @field_validator("email")
    @classmethod
    def single_mailbox(cls, value: str) -> str:
        if not valid_mailbox(value.strip(" ")):
            raise ValueError("请输入有效邮箱地址")
        return value.strip(" ").lower()


class Registration(MailAddress):
    password: str = Field(min_length=10, max_length=128, repr=False)


class AccountCode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(pattern=r"^[0-9]{8}$", repr=False)


class ResetConfirmation(MailAddress, AccountCode):
    new_password: str = Field(min_length=10, max_length=128, repr=False)


ConsentVersion = Literal["observed-usd-inapp-v1", "observed-cny-inapp-v1"]
CONSENT_BY_COUNTRY = {"US": "observed-usd-inapp-v1", "CN": "observed-cny-inapp-v1"}


class PriceAlertCapabilities(BaseModel):
    mode: Literal["own_query_observation"]
    channel: Literal["in_app"]
    consent_version: Literal["observed-usd-inapp-v1"]
    consent_versions: dict[PriceCountry, ConsentVersion]
    supported_price_countries: list[PriceCountry]
    automatic_price_polling: Literal[False]
    external_email: Literal[False]


class Capabilities(BaseModel):
    # Preserve all existing capability sections on the wire.
    model_config = ConfigDict(extra="allow")
    account_email: Literal["disabled", "configured"]
    pricing_regions: dict[PriceCountry, PriceRegion]
    price_alerts: PriceAlertCapabilities
    supported_price_countries: list[PriceCountry]


class AccountMessage(BaseModel):
    detail: str


class User(BaseModel):
    id: str
    email: str
    email_verified: bool


class WatchInput(BaseModel):
    game_id: str = Field(min_length=1, max_length=80)
    target_minor: int | None = Field(default=None, ge=0, le=1_000_000)
    currency: Literal["USD", "CNY"] = "USD"
    country: Literal["US", "CN"] = "US"

    @model_validator(mode="after")
    def currency_matches_country(self):
        if (self.country, self.currency) not in {("US", "USD"), ("CN", "CNY")}:
            raise ValueError("地区与目标价格币种不匹配")
        return self


class AlertInput(BaseModel):
    model_config = {"extra": "forbid", "strict": True}
    enabled: bool
    expected_version: int = Field(ge=0, le=2_000_000_000)
    consent_version: ConsentVersion | None = None

    @model_validator(mode="after")
    def explicit_consent(self):
        if self.enabled and self.consent_version is None:
            raise ValueError("开启前请同意对应地区的一次性主动查价提醒")
        return self


class AlertState(BaseModel):
    state: Literal["off", "armed", "pending", "notified", "failed"]
    version: int
    consent_version: str | None
    mode: Literal["own_query_observation"] = "own_query_observation"
    automatic_price_polling: Literal[False] = False
    external_email: Literal[False] = False


class WatchItem(BaseModel):
    game: Game
    target_minor: int | None
    currency: str
    country: str
    monitoring_status: Literal["not_enabled"] = "not_enabled"
    alert: AlertState
    created_at: str


class FeedbackInput(BaseModel):
    game_id: str = Field(min_length=1, max_length=80)
    kind: Literal["like", "dislike", "owned", "exclude"]


class IndexStatus(BaseModel):
    status: Literal["not_configured", "missing", "ready", "stale", "model_mismatch", "corrupt"]
    active_index_id: str | None
    generation: int
    document_count: int
    dimensions: int | None
    catalog_fingerprint: str | None
    search_method: Literal["exact_cosine"]
    max_documents: int
    provider_probed: Literal[False] = False


class NotificationPayload(BaseModel):
    model_config = {"extra": "forbid", "strict": True}
    kind: Literal["observed_target_price"] = "observed_target_price"
    game_id: str = Field(min_length=1, max_length=80)
    game_title: str = Field(min_length=1, max_length=300)
    price_minor: int = Field(ge=0, le=1_000_000)
    target_minor: int = Field(ge=0, le=1_000_000)
    currency: PriceCurrency = "USD"
    country: PriceCountry = "US"
    provider: PriceProvider = "cheapshark"
    steam_app_id: int | None = Field(default=None, gt=0, le=4294967295)
    edition_scope: Literal["listing", "app", "package"] = "listing"
    package_id: int | None = Field(default=None, gt=0, le=4294967295)
    store: str = Field(min_length=1, max_length=120)
    offer_url: str = Field(min_length=1, max_length=8192)
    observed_at: str = Field(max_length=40)
    source_updated_at: str | None = Field(default=None, max_length=40)
    purchase_eligibility: Literal["not_verified"] = "not_verified"

    @field_validator("observed_at", "source_updated_at")
    @classmethod
    def timestamp_with_timezone(cls, value):
        from datetime import datetime

        if value is not None:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise ValueError("Observation timestamp requires timezone")
        return value

    @model_validator(mode="after")
    def validate_price_source(self) -> Self:
        from urllib.parse import parse_qs, urlsplit

        if (self.currency, self.provider) != PRICE_MARKETS[self.country]:
            raise ValueError("Inconsistent notification market")
        if (self.edition_scope == "package") != (self.package_id is not None):
            raise ValueError("Invalid notification package")
        value = self.offer_url
        if self.country == "CN":
            if (
                self.steam_app_id is None
                or self.store != "Steam"
                or self.edition_scope == "listing"
                or self.source_updated_at is not None
                or value != f"https://store.steampowered.com/app/{self.steam_app_id}/?cc=cn"
            ):
                raise ValueError("Invalid Steam notification")
            return self
        if self.edition_scope != "listing":
            raise ValueError("Invalid CheapShark scope")
        parsed = urlsplit(value)
        query = parse_qs(parsed.query, strict_parsing=True)
        if (
            parsed.scheme != "https"
            or parsed.netloc != "www.cheapshark.com"
            or parsed.path != "/redirect"
            or parsed.fragment
            or set(query) != {"dealID"}
            or len(query["dealID"]) != 1
            or not query["dealID"][0]
            or any(ord(char) < 33 for char in value)
        ):
            raise ValueError("Invalid offer link")
        return self


class NotificationItem(BaseModel):
    id: str
    payload: NotificationPayload
    created_at: str
    read_at: str | None


class NotificationList(BaseModel):
    items: list[NotificationItem]
    total: int
    unread: int


class SteamDirectoryItem(BaseModel):
    appid: int
    name: str
    store_url: str
    source_modified: int | None
    observed_at: float
    metadata_status: Literal["available", "pending"]
    game_id: str | None


class SteamDirectoryPage(BaseModel):
    items: list[SteamDirectoryItem]
    next_appid: int | None
    search_mode: Literal["name_prefix_or_exact_appid"]


class SteamDirectoryStatus(BaseModel):
    status: Literal[
        "disabled",
        "not_configured",
        "worker_not_running",
        "backoff",
        "syncing",
        "never_synced",
        "stale",
        "up_to_date",
    ]
    enabled: bool
    configured: bool
    worker_recent: bool
    source: Literal["steam_istoreservice_games"]
    discovered_games: int
    with_recommendation_metadata: int
    metadata_pending: int
    not_seen_in_last_full: int
    last_success_at: float | None
    last_full_success_at: float | None
    cycle_mode: str
    cycle_in_progress: bool
    pages_committed: int
    rows_seen_in_cycle: int
    cursor: int
    watermark: int
    next_due_at: float
    last_error: str | None
    requests_today: int
    request_budget: int
    poll_interval_seconds: int
    automatic_metadata_enrichment: bool = False
    automatic_price_polling: Literal[False] = False
    notes: list[str]


class MetadataProviderQuality(BaseModel):
    provider: Literal["steam_store", "rawg", "igdb"]
    requests: int = Field(ge=0)
    succeeded: int = Field(ge=0)
    failed: int = Field(ge=0)
    auth_requests: int = Field(ge=0)
    duration_ms_total: float = Field(ge=0)
    duration_ms_max: float = Field(ge=0)
    mean_duration_ms: float | None
    accepted: int = Field(ge=0)
    rejected: int = Field(ge=0)
    skipped: int = Field(ge=0)
    reasons: dict[str, int]
    fields: dict[str, int]


class MetadataQuality(BaseModel):
    status: Literal["not_observed", "observed"]
    window_days: Literal[30] = 30
    window_start_at: float
    observed_batches: int = Field(ge=0)
    last_observed_at: float | None
    providers: list[MetadataProviderQuality]
    notes: list[str]


class EnrichmentStatus(BaseModel):
    status: Literal[
        "disabled",
        "not_configured",
        "worker_not_running",
        "backoff",
        "processing",
        "ready",
        "never_enriched",
    ]
    enabled: bool
    configured: bool
    worker_recent: bool
    jobs_by_state: dict[str, int]
    eligible_metadata: int
    automatic_metadata: int
    last_success_at: float | None
    last_error: str | None
    next_request_at: float
    reserved_requests_today: int
    request_budget: int
    refresh_seconds: int
    retrieval_candidate_limit: int
    metadata_provider: Literal["steam_rawg", "steam_store", "igdb"]
    rawg_configured: bool
    quality: MetadataQuality
    notes: list[str]
