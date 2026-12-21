import asyncio
import hmac
import json
import re
import secrets
import time
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
)
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from playmatch import account_codes
from playmatch.account_mail import send_account_code, valid_mailbox
from playmatch.catalog_search import coverage_sql, metadata_page
from playmatch.catalog_seed import load_catalog
from playmatch.config import Settings, get_settings
from playmatch.database import Database
from playmatch.followup import check_refinement, request_snapshot
from playmatch.metadata_enrichment import enrichment_status
from playmatch.models import (
    CatalogLock,
    FeedbackRecord,
    GameRecord,
    NotificationRecord,
    RunEventRecord,
    RunRecord,
    SessionRecord,
    UserRecord,
    WatchRecord,
)
from playmatch.notifications import (
    CONSENT_VERSION,
    NotificationConsumer,
    alert_payload,
    configure_alert,
    invalidate_alert,
    lock_alerts,
    record_observation,
)
from playmatch.operations import observe
from playmatch.providers.cheapshark import CheapSharkClient
from playmatch.providers.steam_prices import SteamPriceClient
from playmatch.run_queue import RunQueue, database_now, lock_queue
from playmatch.runs import (
    TERMINAL,
    RunExecutor,
    append_event,
    now_iso,
    run_payload,
)
from playmatch.schemas import (
    CONSENT_BY_COUNTRY,
    PRICE_MARKETS,
    AccountCode,
    AccountMessage,
    AlertInput,
    AlertState,
    Capabilities,
    CatalogCoverage,
    Credentials,
    EnrichmentStatus,
    FeedbackInput,
    Game,
    GameList,
    IndexStatus,
    MailAddress,
    NotificationItem,
    NotificationList,
    OfferResponse,
    Registration,
    ResetConfirmation,
    Run,
    RunCreated,
    RunInput,
    SteamDirectoryPage,
    SteamDirectoryStatus,
    User,
    WatchInput,
    WatchItem,
)
from playmatch.security import (
    DUMMY_HASH,
    SESSION_COOKIE,
    VISITOR_COOKIE,
    RateLimiter,
    capability,
    client_ip,
    digest,
    password_hasher,
    validate_origin,
    verify_password,
)
from playmatch.semantic_index import index_status
from playmatch.steam_sync import directory_page, sync_status
from playmatch.workflow import rule_intent


def get_db(request: Request):
    with request.app.state.database.sessions() as session:
        yield session


def optional_user(request: Request, session: Session) -> UserRecord | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    stored = session.get(SessionRecord, digest(token))
    if not stored or stored.expires_at < time.time():
        return None
    return session.get(UserRecord, stored.user_id)


def require_user(request: Request, session: Session) -> UserRecord:
    user = optional_user(request, session)
    if not user:
        raise HTTPException(401, "请先登录")
    return user


def authorize_run(run_id: str, request: Request, session: Session) -> RunRecord:
    record = session.get(RunRecord, run_id)
    if not record:
        raise HTTPException(404, "任务不存在")
    user = optional_user(request, session)
    if record.user_id:
        if not user or user.id != record.user_id:
            raise HTTPException(404, "任务不存在")
    else:
        supplied = request.headers.get("X-Run-Token", "")
        if (
            not supplied
            or not record.capability_hash
            or not hmac.compare_digest(digest(supplied), record.capability_hash)
        ):
            raise HTTPException(404, "任务不存在")
    return record


def game_or_404(session: Session, game_id: str) -> GameRecord:
    game = session.get(GameRecord, game_id)
    if not game:
        raise HTTPException(404, "游戏不存在")
    return game


def set_session(response: Response, session: Session, user_id: str, settings: Settings) -> None:
    token = secrets.token_urlsafe(32)
    session.add(
        SessionRecord(
            token_hash=digest(token),
            user_id=user_id,
            expires_at=time.time() + settings.session_days * 86400,
        )
    )
    session.commit()
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=settings.session_days * 86400,
        path="/",
    )


def watch_payload(row: WatchRecord, session: Session) -> dict:
    return {
        "game": game_or_404(session, row.game_id).payload,
        "target_minor": row.target_minor,
        "currency": row.currency,
        "country": row.country,
        "monitoring_status": "not_enabled",
        "alert": alert_payload(row),
        "created_at": row.created_at,
    }


async def price_response(
    settings: Settings, game_id: str, steam_app_id: int, country: str
) -> OfferResponse:
    """Run one regional lookup, never substituting another region on failure."""
    currency, source = PRICE_MARKETS[country]
    disabled = country == "CN" and not settings.steam_cn_prices_enabled
    if not disabled:
        client = SteamPriceClient() if country == "CN" else CheapSharkClient()
        async with client:
            raw = await client.get_offers(steam_app_id, country)
        try:
            return OfferResponse.from_provider(
                raw=raw, game_id=game_id, steam_app_id=steam_app_id, country=country
            )
        except ValueError:
            # Discard inconsistent data, including notices and links.
            pass
    return OfferResponse(
        game_id=game_id,
        steam_app_id=steam_app_id,
        country=country,
        provider=source,
        currency=None if disabled else currency,
        supported=not disabled,
        offers=[],
        best_offer_id=None,
        fetched_at=None,
        status="unsupported" if disabled else "unavailable",
        notices=[
            "当前未启用中国区人民币报价。" if disabled else "报价来源数据不一致，暂时无法展示。"
        ],
    )


def create_app(settings: Settings | None = None, *, catalog: list[dict] | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        database = Database(settings.database_url)
        database.migrate()
        with database.sessions() as session:
            session.execute(
                update(CatalogLock).where(CatalogLock.id == 1).values(revision=CatalogLock.revision)
            )
            for raw in catalog if catalog is not None else load_catalog():
                game = Game.model_validate(raw)
                existing = session.get(GameRecord, game.id)
                if not existing:
                    session.add(GameRecord(id=game.id, title=game.title, payload=game.model_dump()))
                elif (
                    existing.title != game.title
                    or existing.payload != game.model_dump()
                    or existing.metadata_origin != "manual"
                    or existing.metadata_valid_until is not None
                    or existing.recommendation_blocked
                ):
                    existing.title = game.title
                    existing.payload = game.model_dump()
                    existing.metadata_origin = "manual"
                    existing.metadata_valid_until = None
                    existing.recommendation_blocked = False
            session.commit()
        app.state.database = database
        app.state.executor = (
            RunExecutor(database, settings) if settings.run_execution_mode == "embedded" else None
        )
        app.state.notification_consumer = (
            NotificationConsumer(database) if settings.run_execution_mode == "embedded" else None
        )
        try:
            yield
        finally:
            if app.state.notification_consumer is not None:
                app.state.notification_consumer.close()
            if app.state.executor is not None:
                app.state.executor.close()
            database.close()

    app = FastAPI(title="PlayMatch API", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.rate_limiter = RateLimiter()
    app.state.account_sender = send_account_code

    @app.exception_handler(RequestValidationError)
    async def safe_validation_error(request: Request, exc: RequestValidationError):
        if request.url.path.startswith("/api/v1/auth/"):
            # The default detail includes the supplied value, sometimes the full body.
            errors = exc.errors()
            field = errors[0]["loc"][-1] if errors and errors[0].get("loc") else None
            detail = {
                "email": "请输入有效的邮箱地址。",
                "password": "密码长度需为 10 至 128 位。",
                "new_password": "新密码长度需为 10 至 128 位。",
                "code": "请输入 8 位数字验证码。",
            }.get(field, "账户信息格式有误，请检查后重试。")
            return JSONResponse(
                {"detail": detail},
                status_code=422,
                headers={"Cache-Control": "no-store"},
            )
        return await request_validation_exception_handler(request, exc)

    @app.middleware("http")
    async def guard_requests(request: Request, call_next):
        try:
            if settings.playmatch_env == "production" and request.url.path.startswith("/api/"):
                client_ip(request)
            if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
                validate_origin(request)
        except HTTPException as error:
            return JSONResponse(
                {"detail": error.detail},
                status_code=error.status_code,
                headers={"Cache-Control": "no-store"},
            )
        try:
            response = await call_next(request)
        except SQLAlchemyError:
            if not request.url.path.startswith("/api/v1/auth/"):
                raise
            return JSONResponse(
                {"detail": "账户服务暂不可用，请稍后重试。"},
                status_code=503,
                headers={"Cache-Control": "no-store"},
            )
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.url.path.startswith(
            (
                "/api/v1/auth",
                "/api/v1/runs",
                "/api/v1/watchlist",
                "/api/v1/feedback",
                "/api/v1/notifications",
            )
        ):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/health")
    def health(session: Session = Depends(get_db)):
        return {
            "status": "ok",
            "version": "0.1.0",
            "catalog_count": session.scalar(select(func.count()).select_from(GameRecord)),
        }

    @app.get("/readyz", include_in_schema=False)
    def readyz():
        snapshot = observe(app.state)
        return JSONResponse(
            snapshot.readiness(),
            status_code=200 if snapshot.ready else 503,
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/metrics", include_in_schema=False)
    def metrics():
        return Response(
            observe(app.state, detailed=True).prometheus(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/v1/capabilities", response_model=Capabilities)
    def capabilities(response: Response, session: Session = Depends(get_db)):
        response.headers["Cache-Control"] = "no-store"
        regions = {
            country: {
                "currency": currency,
                "provider": source,
                "enabled": country == "US" or settings.steam_cn_prices_enabled,
            }
            for country, (currency, source) in PRICE_MARKETS.items()
        }
        enabled_countries = [key for key, region in regions.items() if region["enabled"]]
        return {
            "catalog_mode": "mixed"
            if session.scalar(
                select(GameRecord.id)
                .where(GameRecord.payload["metadata_status"].as_string() == "provider")
                .limit(1)
            )
            is not None
            else "curated_starter",
            "catalog_count": session.scalar(select(func.count()).select_from(GameRecord)),
            "agent_mode": "llm" if settings.llm_enabled else "rules",
            "account_email": "configured" if settings.account_email_enabled else "disabled",
            "retrieval_mode": settings.retrieval_mode,
            "embedding_configured": settings.embedding_enabled,
            "catalog_import": "operator_cli",
            "semantic_catalog_limit": 5000 if settings.retrieval_mode == "indexed_hybrid" else 128,
            "catalog_collection": "review_bundle_cli",
            "metadata_enrichment": {
                "enabled": settings.metadata_enrichment_enabled,
                "configured": settings.metadata_configured,
                "provider": settings.metadata_provider,
                "status_url": "/api/v1/catalog/enrichment/status",
            },
            "candidate_generation": "sql_semantic_rrf"
            if settings.retrieval_mode == "indexed_hybrid"
            else "sql_postings_then_rerank",
            "recommendation_options": {
                "reranker": "evidence_v1",
                "max_pool": 32,
                "max_turns": 4,
                "personalization_requires_login": True,
            },
            "candidate_limit": settings.retrieval_candidate_limit,
            "steam_directory": {
                "status_url": "/api/v1/catalog/steam/status",
                "browse_url": "/api/v1/catalog/steam/games",
                "metadata_separate": True,
            },
            "pricing_provider": "cheapshark",
            "pricing_currency": "USD",
            "pricing_regions": regions,
            "supported_price_countries": enabled_countries,
            "notification_monitoring": "not_enabled",
            "price_alerts": {
                "mode": "own_query_observation",
                "channel": "in_app",
                "consent_version": CONSENT_VERSION,
                "automatic_price_polling": False,
                "external_email": False,
                "supported_price_countries": enabled_countries,
                "consent_versions": {key: CONSENT_BY_COUNTRY[key] for key in enabled_countries},
            },
            "execution_mode": "durable_sql_" + settings.run_execution_mode,
            "run_max_attempts": settings.run_max_attempts,
            "limitations": [
                "目录包含来源整理记录、审核导入及可选的多来源资料补全；运行状态与覆盖量分别展示。",
                "默认 BM25；向量融合需显式配置，实际模式与降级原因见每次任务。",
                "美国区由 CheapShark 提供美元报价，中国区查询 Steam 商店人民币标价。"
                if settings.steam_cn_prices_enabled
                else "仅启用 CheapShark 美国区美元报价，当前未启用中国区人民币报价。",
                "版本与地区激活资格未核验的报价不会标记为保证可购买的最低价。",
                "收藏不自动开启提醒；可明确开启主动查价站内提醒，无后台抓价和价格邮件发送。",
                "推荐任务持久入队；工作进程中断后在租约到期时接续安全阶段，外部只读调用可能重试。",
            ],
        }

    @app.get("/api/v1/retrieval/index", response_model=IndexStatus)
    def retrieval_index(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return index_status(request.app.state.database, settings)

    @app.get("/api/v1/catalog/coverage", response_model=CatalogCoverage)
    def coverage(response: Response, session: Session = Depends(get_db)):
        response.headers["Cache-Control"] = "no-store"
        return coverage_sql(session)

    @app.get("/api/v1/catalog/enrichment/status", response_model=EnrichmentStatus)
    def metadata_status(response: Response, session: Session = Depends(get_db)):
        response.headers["Cache-Control"] = "no-store"
        return enrichment_status(session, settings)

    @app.get("/api/v1/catalog/steam/status", response_model=SteamDirectoryStatus)
    def steam_status(response: Response, session: Session = Depends(get_db)):
        response.headers["Cache-Control"] = "no-store"
        return sync_status(session, settings)

    @app.get("/api/v1/catalog/steam/games", response_model=SteamDirectoryPage)
    def steam_games(
        response: Response,
        q: str = Query(default="", max_length=100),
        after_appid: int = Query(default=0, ge=0, le=4294967295),
        limit: int = Query(default=24, ge=1, le=100),
        session: Session = Depends(get_db),
    ):
        response.headers["Cache-Control"] = "no-store"
        return directory_page(session, q=q, after_appid=after_appid, limit=limit)

    @app.get("/api/v1/games", response_model=GameList)
    def games(
        q: str = Query(default="", max_length=200),
        theme: str = Query(default="", max_length=50),
        limit: int = Query(default=24, ge=1, le=100),
        offset: int = Query(default=0, ge=0, le=100000),
        session: Session = Depends(get_db),
    ):
        return metadata_page(session, q=q, theme=theme, limit=limit, offset=offset)

    @app.get("/api/v1/games/{game_id}", response_model=Game)
    def game(game_id: str, session: Session = Depends(get_db)):
        return game_or_404(session, game_id).payload

    @app.get("/api/v1/games/{game_id}/offers", response_model=OfferResponse)
    async def offers(
        game_id: str,
        request: Request,
        response: Response,
        country: str = Query(default="US", pattern="^(US|CN)$"),
        session: Session = Depends(get_db),
    ):
        response.headers["Cache-Control"] = "no-store"
        steam_app_id = game_or_404(session, game_id).payload["steam_app_id"]
        session.rollback()  # Return the database connection before provider I/O.
        app.state.rate_limiter.check("offers:" + client_ip(request), 30)
        return await price_response(settings, game_id, steam_app_id, country)

    # Python 3.12 and 3.13 use different phrases for HTTP 422.
    validation_response = {422: {"model": AccountMessage, "description": "Unprocessable Content"}}
    code_responses = {
        **validation_response,
        429: {"model": AccountMessage},
        503: {"model": AccountMessage},
    }
    confirmation_responses = {**code_responses, 400: {"model": AccountMessage}}

    @app.post(
        "/api/v1/auth/register", response_model=User, status_code=201, responses=validation_response
    )
    def register(
        body: Registration, request: Request, response: Response, session: Session = Depends(get_db)
    ):
        app.state.rate_limiter.check("register:" + client_ip(request), 8)
        user = UserRecord(
            id=str(uuid4()),
            email=body.email,
            password_hash=password_hasher.hash(body.password),
            created_at=now_iso(),
        )
        session.add(user)
        try:
            session.flush()
            set_session(response, session, user.id, settings)
        except IntegrityError as error:
            session.rollback()
            raise HTTPException(409, "该邮箱已注册") from error
        return user

    @app.post("/api/v1/auth/login", response_model=User, responses=validation_response)
    def login(
        body: Credentials, request: Request, response: Response, session: Session = Depends(get_db)
    ):
        app.state.rate_limiter.check("login:" + client_ip(request), 15)
        user = session.scalar(select(UserRecord).where(UserRecord.email == body.email))
        matched = verify_password(user.password_hash if user else DUMMY_HASH, body.password)
        if not user or not matched:
            raise HTTPException(401, "邮箱或密码错误")
        # A concurrent reset must either invalidate this new session or win
        # before issuance. Do not create a session using an obsolete hash.
        locked = session.execute(
            update(UserRecord)
            .where(UserRecord.id == user.id, UserRecord.password_hash == user.password_hash)
            .values(email_verified=UserRecord.email_verified)
        )
        if locked.rowcount != 1:
            raise HTTPException(401, "邮箱或密码错误")
        session.refresh(user)
        previous = request.cookies.get(SESSION_COOKIE)
        if previous:
            session.execute(
                delete(SessionRecord).where(SessionRecord.token_hash == digest(previous))
            )
        set_session(response, session, user.id, settings)
        return user

    def account_limit(request, purpose, email, *, sending):
        if not settings.account_email_enabled:
            raise HTTPException(503, "账户邮件服务尚未启用。")
        limiter = app.state.rate_limiter
        action = "send" if sending else "confirm"
        prefix = f"account-{purpose}-{action}:"
        limiter.check(prefix + "ip:" + client_ip(request), 8 if sending else 20)
        key = prefix + "address:" + digest(email)
        if sending:
            limiter.check(key, 1, account_codes.COOLDOWN)
            limiter.check(key + ":hour", 6, 3600)
        else:
            limiter.check(key, 15, 600)

    @app.post(
        "/api/v1/auth/email-verification/request",
        status_code=202,
        response_model=AccountMessage,
        responses=code_responses,
    )
    def request_verification(
        request: Request, tasks: BackgroundTasks, session: Session = Depends(get_db)
    ):
        user = require_user(request, session)
        if not valid_mailbox(user.email):
            raise HTTPException(422, "该账户邮箱格式暂不支持验证。")
        account_limit(request, "verify", user.email, sending=True)
        if not user.email_verified:
            tasks.add_task(
                account_codes.deliver,
                app.state,
                user.email,
                "verify",
                digest(request.cookies[SESSION_COOKIE]),
            )
        # Request-scoped dependencies outlive background tasks. Release the
        # authentication connection before opening another one for issuance.
        session.rollback()
        return {"detail": "若邮箱尚未验证，请查收验证码，10 分钟内有效。"}

    @app.post(
        "/api/v1/auth/email-verification/confirm",
        response_model=User,
        responses=confirmation_responses,
    )
    def confirm_verification(
        body: AccountCode, request: Request, session: Session = Depends(get_db)
    ):
        user = require_user(request, session)
        account_limit(request, "verify", user.email, sending=False)
        email, user_id = user.email, user.id
        session.rollback()  # Release the authentication read before taking the write lock.
        if not account_codes.confirm(
            app.state,
            email,
            "verify",
            body.code,
            session_hash=digest(request.cookies[SESSION_COOKIE]),
        ):
            raise HTTPException(400, "验证码无效或已过期，请检查后重试。")
        return {"id": user_id, "email": email, "email_verified": True}

    @app.post(
        "/api/v1/auth/password-reset/request",
        status_code=202,
        response_model=AccountMessage,
        responses=code_responses,
    )
    def request_password_reset(body: MailAddress, request: Request, tasks: BackgroundTasks):
        account_limit(request, "reset", body.email, sending=True)
        tasks.add_task(account_codes.deliver, app.state, body.email, "reset")
        return {"detail": "如果该邮箱已注册，请查收重置验证码，10 分钟内有效。"}

    @app.post(
        "/api/v1/auth/password-reset/confirm", status_code=204, responses=confirmation_responses
    )
    def confirm_password_reset(
        body: ResetConfirmation,
        request: Request,
        response: Response,
        session: Session = Depends(get_db),
    ):
        account_limit(request, "reset", body.email, sending=False)
        current = optional_user(request, session)
        clear_cookie = current is not None and current.email == body.email
        session.rollback()
        if not account_codes.confirm(
            app.state, body.email, "reset", body.code, new_password=body.new_password
        ):
            raise HTTPException(400, "验证码无效或已过期，请检查后重试。")
        if clear_cookie:
            response.delete_cookie(
                SESSION_COOKIE,
                path="/",
                httponly=True,
                secure=settings.cookie_secure,
                samesite="lax",
            )

    @app.post("/api/v1/auth/logout", status_code=204)
    def logout(request: Request, response: Response, session: Session = Depends(get_db)):
        token = request.cookies.get(SESSION_COOKIE)
        if token:
            session.execute(delete(SessionRecord).where(SessionRecord.token_hash == digest(token)))
            session.commit()
        response.delete_cookie(
            SESSION_COOKIE, path="/", httponly=True, secure=settings.cookie_secure, samesite="lax"
        )

    @app.get("/api/v1/auth/me", response_model=User)
    def me(request: Request, session: Session = Depends(get_db)):
        user = require_user(request, session)
        return user

    @app.post("/api/v1/runs", response_model=RunCreated, status_code=202)
    def create_run(
        body: RunInput,
        request: Request,
        response: Response,
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=16, max_length=128),
        session: Session = Depends(get_db),
    ):
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", idempotency_key):
            raise HTTPException(422, "Idempotency-Key 必须为16至128位安全随机标识")
        user = optional_user(request, session)
        visitor = request.cookies.get(VISITOR_COOKIE, "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{40,64}", visitor):
            visitor = secrets.token_urlsafe(32)
        scope = "user:" + user.id if user else "anon:" + digest(visitor)
        parent = None
        if body.parent_run_id:
            parent = authorize_run(body.parent_run_id, request, session)
            if parent.user_id != (user.id if user else None):
                raise HTTPException(404, "任务不存在")
        if body.personalize and not user:
            raise HTTPException(401, "请登录后使用偏好排序。")
        snapshot = request_snapshot(body, parent)
        if parent:
            # Parse only the new turn, outside the admission lock. Distinguish
            # an explicit textual budget from one inherited by the child.
            check_refinement(snapshot, rule_intent({**snapshot, "budget_minor": None}))
        payload_hash = digest(json.dumps(snapshot, sort_keys=True, ensure_ascii=False))
        key_hash = digest(idempotency_key)
        # Serialize idempotency and capacity admission in the same transaction.
        lock_queue(session)
        existing = session.scalar(
            select(RunRecord).where(
                RunRecord.idempotency_scope == scope, RunRecord.idempotency_key_hash == key_hash
            )
        )

        def created(record):
            if not user:
                response.set_cookie(
                    VISITOR_COOKIE,
                    visitor,
                    httponly=True,
                    secure=settings.cookie_secure,
                    samesite="lax",
                    max_age=30 * 86400,
                    path="/",
                )
            return {
                "id": record.id,
                "status": record.status,
                "access_token": None if user else capability(visitor, record.id),
            }

        if existing:
            if existing.payload_hash != payload_hash:
                raise HTTPException(409, "相同幂等键已用于不同请求")
            return created(existing)
        app.state.rate_limiter.check("run:" + scope, 12)
        app.state.rate_limiter.check("run-ip:" + client_ip(request), 40)
        if (
            session.scalar(
                select(func.count())
                .select_from(RunRecord)
                .where(RunRecord.status.in_(["queued", "running"]))
            )
            >= settings.max_pending_runs
        ):
            raise HTTPException(503, "推荐队列已满，请稍后重试", headers={"Retry-After": "10"})
        run_id = str(uuid4())
        record = RunRecord(
            id=run_id,
            user_id=user.id if user else None,
            capability_hash=None if user else digest(capability(visitor, run_id)),
            idempotency_scope=scope,
            idempotency_key_hash=key_hash,
            payload_hash=payload_hash,
            query=body.query,
            request_payload=snapshot,
            status="queued",
            mode="llm" if settings.llm_enabled else "rules",
            intent={},
            results=[],
            warnings=[],
            agent_state={},
            created_at=now_iso(),
            completed_at=None,
            deadline_at=database_now(session) + settings.run_timeout_seconds,
        )
        try:
            session.add(record)
            session.flush()
            append_event(
                session, run_id, "progress", {"stage": "queued", "message": "推荐任务已进入队列"}
            )
            session.commit()
        except IntegrityError:
            session.rollback()
            existing = session.scalar(
                select(RunRecord).where(
                    RunRecord.idempotency_scope == scope, RunRecord.idempotency_key_hash == key_hash
                )
            )
            if not existing or existing.payload_hash != payload_hash:
                raise HTTPException(409, "幂等请求冲突") from None
            return created(existing)
        return created(record)

    @app.get("/api/v1/runs/{run_id}", response_model=Run)
    def get_run(run_id: str, request: Request, session: Session = Depends(get_db)):
        return run_payload(authorize_run(run_id, request, session))

    @app.post("/api/v1/runs/{run_id}/cancel", response_model=Run)
    def cancel_run(run_id: str, request: Request, session: Session = Depends(get_db)):
        authorize_run(run_id, request, session)
        record = RunQueue(app.state.database, settings).cancel(session, run_id)
        session.commit()
        return run_payload(record)

    @app.get("/api/v1/runs/{run_id}/events")
    async def run_events(
        run_id: str,
        request: Request,
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
        session: Session = Depends(get_db),
    ):
        authorize_run(run_id, request, session)
        # Yield dependencies can outlive the entire streaming response. Release
        # this authentication transaction before streaming; each polling read
        # below opens and closes its own short-lived session.
        session.close()
        if last_event_id is not None and (not last_event_id.isdigit() or len(last_event_id) > 12):
            raise HTTPException(422, "无效的 Last-Event-ID")
        after = int(last_event_id or 0)

        async def stream():
            nonlocal after
            idle = 0
            while not await request.is_disconnected():
                with app.state.database.sessions() as fresh:
                    # One statement gives events and status the same snapshot.
                    # A later commit cannot mark this batch terminal without
                    # also including its result and done. The outer join keeps
                    # a status row even when Last-Event-ID is up to date.
                    rows = fresh.execute(
                        select(
                            RunRecord.status,
                            RunEventRecord.sequence,
                            RunEventRecord.event,
                            RunEventRecord.payload,
                        )
                        .outerjoin(
                            RunEventRecord,
                            (RunEventRecord.run_id == RunRecord.id)
                            & (RunEventRecord.sequence > after),
                        )
                        .where(RunRecord.id == run_id)
                        .order_by(RunEventRecord.sequence)
                    ).all()
                if not rows:
                    break
                status = rows[0].status
                for _, sequence, name, payload in rows:
                    if sequence is None:
                        continue
                    yield f"id: {sequence}\nevent: {name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    after = sequence
                if status in TERMINAL:
                    break
                idle += 1
                if idle % 30 == 0:
                    yield ": ping\n\n"
                await asyncio.sleep(0.15)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/v1/watchlist")
    def watchlist(request: Request, session: Session = Depends(get_db)):
        user = require_user(request, session)
        rows = session.scalars(
            select(WatchRecord)
            .where(WatchRecord.user_id == user.id)
            .order_by(WatchRecord.created_at.desc())
        )
        return {"items": [watch_payload(row, session) for row in rows]}

    @app.post("/api/v1/watchlist", response_model=WatchItem)
    def save_watchlist(body: WatchInput, request: Request, session: Session = Depends(get_db)):
        user = require_user(request, session)
        game_or_404(session, body.game_id)
        lock_alerts(session)
        row = session.scalar(
            select(WatchRecord).where(
                WatchRecord.user_id == user.id, WatchRecord.game_id == body.game_id
            )
        )
        if row:
            if (row.target_minor, row.currency, row.country) != (
                body.target_minor,
                body.currency,
                body.country,
            ):
                invalidate_alert(session, row)
            row.target_minor, row.currency, row.country = (
                body.target_minor,
                body.currency,
                body.country,
            )
        else:
            row = WatchRecord(
                id=str(uuid4()),
                user_id=user.id,
                game_id=body.game_id,
                target_minor=body.target_minor,
                currency=body.currency,
                country=body.country,
                monitoring_enabled=False,
                created_at=now_iso(),
            )
            session.add(row)
        session.commit()
        return watch_payload(row, session)

    @app.delete("/api/v1/watchlist/{game_id}", status_code=204)
    def remove_watchlist(game_id: str, request: Request, session: Session = Depends(get_db)):
        user = require_user(request, session)
        lock_alerts(session)
        row = session.scalar(
            select(WatchRecord).where(
                WatchRecord.user_id == user.id,
                WatchRecord.game_id == game_id,
            )
        )
        if row is not None:
            invalidate_alert(session, row)
            session.delete(row)
        session.commit()

    @app.put("/api/v1/watchlist/{game_id}/alert", response_model=AlertState)
    def set_price_alert(
        game_id: str, body: AlertInput, request: Request, session: Session = Depends(get_db)
    ):
        user = require_user(request, session)
        app.state.rate_limiter.check("alert-config:" + user.id, 30)
        watch = configure_alert(
            session,
            user.id,
            game_id,
            body,
            steam_cn_prices_enabled=settings.steam_cn_prices_enabled,
        )
        session.commit()
        return alert_payload(watch)

    @app.post("/api/v1/watchlist/{game_id}/check", response_model=OfferResponse)
    async def check_price_alert(game_id: str, request: Request, session: Session = Depends(get_db)):
        user = require_user(request, session)
        user_id = user.id
        app.state.rate_limiter.check("alert-check:" + user_id, 5)
        watch = session.scalar(
            select(WatchRecord).where(
                WatchRecord.user_id == user_id,
                WatchRecord.game_id == game_id,
            )
        )
        if watch is None:
            raise HTTPException(404, "收藏不存在")
        if watch.alert_state != "armed":
            raise HTTPException(409, "请先开启查价提醒；每次开启只生成一条通知")
        country = watch.country
        if country == "CN" and not settings.steam_cn_prices_enabled:
            raise HTTPException(409, "当前未启用中国区查价，仍可关闭提醒")
        if (
            country not in PRICE_MARKETS
            or watch.currency != PRICE_MARKETS[country][0]
            or watch.alert_consent != CONSENT_BY_COUNTRY[country]
            or watch.target_minor is None
        ):
            raise HTTPException(409, "收藏地区或授权已变化，请重新设置提醒")
        game = dict(game_or_404(session, game_id).payload)
        watch_id, version = watch.id, watch.alert_version
        started = database_now(session)
        session.rollback()  # Never hold a connection/transaction during provider HTTP.
        result = await price_response(settings, game_id, game["steam_app_id"], country)
        try:
            with request.app.state.database.sessions() as fresh, fresh.begin():
                current_user = optional_user(request, fresh)
                if current_user is None or current_user.id != user_id:
                    raise HTTPException(401, "会话已失效，未写入提醒")
                lock_alerts(fresh)
                current_watch = fresh.scalar(
                    select(WatchRecord).where(
                        WatchRecord.user_id == user_id,
                        WatchRecord.game_id == game_id,
                    )
                )
                if (
                    current_watch is None
                    or current_watch.id != watch_id
                    or current_watch.alert_version != version
                ):
                    result.alert_evaluation = "stale"
                else:
                    result.alert_evaluation = record_observation(
                        fresh,
                        user_id,
                        game,
                        result.model_dump(),
                        started,
                    )
        except SQLAlchemyError:
            result.alert_evaluation = "save_failed"
        return result

    @app.get("/api/v1/notifications", response_model=NotificationList)
    def notifications(
        request: Request,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0, le=100000),
        session: Session = Depends(get_db),
    ):
        user = require_user(request, session)
        query = select(NotificationRecord).where(NotificationRecord.user_id == user.id)
        rows = session.scalars(
            query.order_by(
                NotificationRecord.created_at.desc(),
                NotificationRecord.id.desc(),
            )
            .offset(offset)
            .limit(limit)
        )

        def payload(row):
            return {
                "id": row.id,
                "payload": row.payload,
                "created_at": row.created_at,
                "read_at": row.read_at,
            }

        return {
            "items": [payload(row) for row in rows],
            "total": session.scalar(
                select(func.count())
                .select_from(NotificationRecord)
                .where(NotificationRecord.user_id == user.id)
            ),
            "unread": session.scalar(
                select(func.count())
                .select_from(NotificationRecord)
                .where(NotificationRecord.user_id == user.id, NotificationRecord.read_at.is_(None))
            ),
        }

    @app.post("/api/v1/notifications/{notification_id}/read", response_model=NotificationItem)
    def read_notification(
        notification_id: str, request: Request, session: Session = Depends(get_db)
    ):
        user = require_user(request, session)
        session.execute(
            update(NotificationRecord)
            .where(
                NotificationRecord.id == notification_id,
                NotificationRecord.user_id == user.id,
                NotificationRecord.read_at.is_(None),
            )
            .values(read_at=now_iso())
        )
        row = session.scalar(
            select(NotificationRecord).where(
                NotificationRecord.id == notification_id,
                NotificationRecord.user_id == user.id,
            )
        )
        if row is None:
            raise HTTPException(404, "通知不存在")
        session.commit()
        return {
            "id": row.id,
            "payload": row.payload,
            "created_at": row.created_at,
            "read_at": row.read_at,
        }

    @app.delete("/api/v1/notifications/{notification_id}", status_code=204)
    def delete_notification(
        notification_id: str, request: Request, session: Session = Depends(get_db)
    ):
        user = require_user(request, session)
        session.execute(
            delete(NotificationRecord).where(
                NotificationRecord.id == notification_id,
                NotificationRecord.user_id == user.id,
            )
        )
        session.commit()  # Deleting inbox history does not rearm its subscription.

    @app.get("/api/v1/feedback")
    def get_feedback(request: Request, session: Session = Depends(get_db)):
        user = require_user(request, session)
        return {
            "items": [
                {"game_id": row.game_id, "kind": row.kind, "created_at": row.created_at}
                for row in session.scalars(
                    select(FeedbackRecord).where(FeedbackRecord.user_id == user.id)
                )
            ]
        }

    @app.post("/api/v1/feedback", status_code=201)
    def feedback(body: FeedbackInput, request: Request, session: Session = Depends(get_db)):
        user = require_user(request, session)
        game_or_404(session, body.game_id)
        if body.kind in {"like", "dislike"}:
            opposite = "dislike" if body.kind == "like" else "like"
            session.execute(
                delete(FeedbackRecord).where(
                    FeedbackRecord.user_id == user.id,
                    FeedbackRecord.game_id == body.game_id,
                    FeedbackRecord.kind == opposite,
                )
            )
        row = session.scalar(
            select(FeedbackRecord).where(
                FeedbackRecord.user_id == user.id,
                FeedbackRecord.game_id == body.game_id,
                FeedbackRecord.kind == body.kind,
            )
        )
        if not row:
            row = FeedbackRecord(
                id=str(uuid4()),
                user_id=user.id,
                game_id=body.game_id,
                kind=body.kind,
                created_at=now_iso(),
            )
            session.add(row)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
        return {"game_id": body.game_id, "kind": body.kind, "saved": True}

    @app.delete("/api/v1/feedback/{game_id}/{kind}", status_code=204)
    def delete_feedback(
        game_id: str, kind: str, request: Request, session: Session = Depends(get_db)
    ):
        user = require_user(request, session)
        session.execute(
            delete(FeedbackRecord).where(
                FeedbackRecord.user_id == user.id,
                FeedbackRecord.game_id == game_id,
                FeedbackRecord.kind == kind,
            )
        )
        session.commit()

    @app.get("/api/v1/providers/health")
    def providers_health():
        return {
            "cheapshark": {
                "status": "configured_unprobed",
                "currency": "USD",
                "countries": ["US"],
                "live_probe_performed": False,
            },
            "igdb": {
                "status": "configured_unprobed"
                if settings.igdb_client_id and settings.igdb_client_secret
                else "not_configured",
                "catalog_sync_enabled": False,
            },
            "steam_store": {
                "status": "configured_unprobed",
                "selected": settings.metadata_provider in {"steam_store", "steam_rawg"},
                "live_probe_performed": False,
                "endpoint_support": "undocumented_best_effort",
                "cn_prices": {
                    "status": "configured_unprobed"
                    if settings.steam_cn_prices_enabled
                    else "disabled",
                    "currency": "CNY",
                    "country": "CN",
                },
            },
            "rawg": {
                "status": "configured_unprobed" if settings.rawg_configured else "not_configured",
                "selected": settings.metadata_provider == "steam_rawg",
                "optional": True,
                "live_probe_performed": False,
            },
            "notifications": {
                "status": "in_app_outbox",
                "trigger": "explicit_own_query",
                "external_email": False,
                "automatic_price_polling": False,
            },
            "limitations": [
                "健康页不进行外部调用；未把未检查的来源标为健康。",
                "仅用户触发的报价请求，没有后台价格轮询。",
            ],
        }

    return app


app = create_app()
