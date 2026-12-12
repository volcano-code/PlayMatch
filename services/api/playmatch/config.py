import re
from functools import lru_cache
from ipaddress import IPv4Address
from typing import Literal, Self
from urllib.parse import urlparse

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from playmatch.account_mail import valid_mailbox


def valid_public_origin(value: str) -> bool:
    if not re.fullmatch(r"https://[a-z0-9.-]+(?::[1-9][0-9]{0,4})?", value):
        return False
    url = urlparse(value)
    host = url.hostname or ""
    try:
        if url.port == 443:
            return False  # Browsers omit the default port in Origin.
    except ValueError:
        return False
    return _valid_hostname(host)


def _valid_hostname(host: str) -> bool:
    # Browsers canonicalize internet-number forms such as 127.1 and 0x7f000001.
    if re.fullmatch(r"[0-9]+|0x[0-9a-f]*", host.rsplit(".", 1)[-1]):
        try:
            return str(IPv4Address(host)) == host
        except ValueError:
            return False
    return len(host) <= 253 and all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split(".")
    )


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    playmatch_env: Literal["local", "production"] = "local"
    playmatch_proxy_secret: SecretStr = SecretStr("")
    account_email_enabled: bool = False
    account_code_secret: SecretStr = SecretStr("")
    smtp_host: str = ""
    smtp_port: int = Field(default=465, ge=1, le=65535)
    smtp_security: Literal["ssl", "starttls"] = "ssl"
    smtp_username: str = Field(default="", repr=False)
    smtp_password: SecretStr = SecretStr("")
    smtp_from: str = Field(default="", repr=False)
    database_url: str = Field(default="sqlite:///./.state/playmatch.db", repr=False)
    allowed_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    cookie_secure: bool = False
    session_days: int = Field(default=7, ge=1, le=30)
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = Field(default="", repr=False)
    llm_model: str = ""
    igdb_client_id: str = ""
    igdb_client_secret: str = Field(default="", repr=False)
    rawg_api_key: SecretStr = SecretStr("")
    metadata_provider: Literal["steam_rawg", "steam_store", "igdb"] = "steam_rawg"
    llm_timeout_seconds: float = Field(default=20, ge=1, le=60)
    run_workers: int = Field(default=2, ge=1, le=8)
    max_pending_runs: int = Field(default=24, ge=1, le=100)
    run_timeout_seconds: int = Field(default=90, ge=10, le=300)
    run_execution_mode: Literal["embedded", "external"] = "embedded"
    run_lease_seconds: float = Field(default=15, ge=3, le=60, allow_inf_nan=False)
    run_poll_seconds: float = Field(default=0.25, ge=0.05, le=5, allow_inf_nan=False)
    run_max_attempts: int = Field(default=3, ge=1, le=5)

    retrieval_mode: Literal["keyword_baseline", "bm25", "hybrid", "indexed_hybrid"] = "bm25"
    embedding_base_url: str = ""
    embedding_model: str = ""
    embedding_revision: str = Field(default="", max_length=128)
    embedding_api_key: str = Field(default="", repr=False)
    embedding_timeout_seconds: float = Field(default=8, ge=0.1, le=20, allow_inf_nan=False)
    semantic_min_score: float = Field(default=0.65, ge=0, le=1, allow_inf_nan=False)

    steam_cn_prices_enabled: bool = True
    steam_web_api_key: SecretStr = SecretStr("")
    steam_sync_enabled: bool = False
    steam_sync_interval_seconds: int = Field(default=600, ge=300, le=86400)
    steam_full_sync_seconds: int = Field(default=604800, ge=86400, le=2592000)
    steam_sync_page_size: int = Field(default=5000, ge=1, le=5000)
    steam_sync_daily_requests: int = Field(default=1000, ge=1, le=10000)

    metadata_enrichment_enabled: bool = False
    metadata_batch_size: int = Field(default=10, ge=1, le=10)
    metadata_daily_requests: int = Field(default=600, ge=6, le=10000)
    metadata_refresh_seconds: int = Field(default=604800, ge=3600, le=2592000)
    retrieval_candidate_limit: int = Field(default=256, ge=32, le=512)

    @model_validator(mode="after")
    def account_settings(self) -> Self:
        proxy = self.playmatch_proxy_secret.get_secret_value()
        key = self.account_code_secret.get_secret_value()
        credential = self.smtp_password.get_secret_value()
        if proxy and not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", proxy):
            raise ValueError("Invalid internal proxy secret")
        if self.account_email_enabled and (
            not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", key)
            or not _valid_hostname(self.smtp_host.lower())
            or not valid_mailbox(self.smtp_from)
            or not self.smtp_username.strip()
            or not credential.strip()
            or not self.smtp_username.isascii()
            or not credential.isascii()
            or not self.smtp_username.isprintable()
            or not credential.isprintable()
            or key in {proxy, credential}
            or proxy == credential
        ):
            raise ValueError(
                "Account email requires an independent code key and valid TLS SMTP settings"
            )
        return self

    @model_validator(mode="after")
    def production_requirements(self) -> Self:
        if self.playmatch_env == "local":
            return self
        if not self.cookie_secure or self.run_execution_mode != "external":
            raise ValueError("Production requires Secure cookies and an external worker")
        # Also used as the gateway Host. Accept only a single canonical browser origin.
        if not valid_public_origin(self.allowed_origins):
            raise ValueError("Production requires one canonical HTTPS origin")
        if not re.fullmatch(
            r"postgresql(?:[+]psycopg)?://[a-zA-Z0-9_-]+:[a-zA-Z0-9_-]{32,}"
            r"@[a-zA-Z0-9.-]+(?::[0-9]{1,5})?/[a-zA-Z0-9_-]+",
            self.database_url,
        ):
            raise ValueError("Use a PostgreSQL URL with a URL-safe password of 32+ characters")
        db = urlparse(self.database_url)
        if not _valid_hostname(db.hostname or "") or db.port == 0:
            raise ValueError("Invalid database host or port")
        if db.password in {
            self.playmatch_proxy_secret.get_secret_value(),
            self.account_code_secret.get_secret_value(),
            self.smtp_password.get_secret_value(),
        }:
            raise ValueError("Use separate service credentials")
        return self

    @property
    def metadata_configured(self) -> bool:
        if self.metadata_provider in {"steam_rawg", "steam_store"}:
            return True
        return bool(self.igdb_client_id.strip() and self.igdb_client_secret.strip())

    @property
    def rawg_configured(self) -> bool:
        return self.metadata_provider == "steam_rawg" and bool(
            self.rawg_api_key.get_secret_value().strip()
        )

    @property
    def embedding_enabled(self) -> bool:
        try:
            parsed = urlparse(self.embedding_base_url)
            local = parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
            return bool(
                self.embedding_model
                and parsed.hostname
                and (local or (parsed.scheme == "https" and self.embedding_api_key))
                and not parsed.username
                and not parsed.password
                and not parsed.query
                and not parsed.fragment
                and (parsed.port is None or 1 <= parsed.port <= 65535)
            )
        except ValueError:
            return False

    @property
    def llm_enabled(self) -> bool:
        parsed = urlparse(self.llm_base_url)
        safe_base = parsed.scheme == "https" or (
            parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        )
        return bool(
            self.llm_api_key
            and self.llm_model
            and safe_base
            and parsed.hostname
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
        )

    @property
    def origins(self) -> set[str]:
        return {
            item.strip().rstrip("/") for item in self.allowed_origins.split(",") if item.strip()
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()
