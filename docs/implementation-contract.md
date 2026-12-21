# PlayMatch implementation contract and compatibility history

> This document began as the v0.1 implementation contract. Its original API shapes and early assumptions are historical snapshots, not a complete description of the current v0.8 runtime. For current runtime behavior, use README.md, docs/deployment.md, the current OpenAPI export, and the v0.4–v0.8 stage documents. Do not implement against an early section without checking the later extension that supersedes it.

Current implementation baseline: v0.8 (2026-10-22). The project uses Next.js/TypeScript, FastAPI/Pydantic/SQLAlchemy, LangGraph, SQLite for local quickstart, PostgreSQL in Compose, SQL-backed durable recommendation runs, and independent optional ingestion workers. See [validation-v08.md](validation-v08.md) for the recorded acceptance evidence and limits.

---

# PlayMatch implementation contract v0.1

This is the first working release of the approved eight-week plan, not a claim that all milestones are complete.
Repository: https://github.com/volcano-code/PlayMatch
Implemented v0.1 stack: Next.js/TypeScript web, FastAPI/Pydantic/SQLAlchemy API, LangGraph workflow, PostgreSQL container configuration with SQLite local quickstart. Redis/Celery distributed execution is a later milestone; no inactive worker is presented as production functionality.

## Ownership
- Backend agent: services/api/**, services/worker/**, root pyproject.toml and uv.lock, packages/contracts/openapi.json (exported).
- Frontend agent: apps/web/** only.
- Data agent: data/**, services/api/playmatch/providers/**, services/api/playmatch/catalog_seed.py, tests/provider/**, scripts/probe_providers.py, docs/data-sources.md.
- Root: infra, Dockerfiles/Compose, GitHub Actions, end-to-end tests, root docs, integration corrections.
No agent should commit or push; root handles GitHub writes.
Do not modify another ownership area without sending a message.

## Public API
Base /api/v1. Errors {"detail": string | structured validation errors}. Monetary amounts are integer minor units; currency always explicit.
- GET /health => {"status":"ok","version":"0.1.0","catalog_count":N}
- GET /api/v1/capabilities => object with catalog_mode ("curated_starter" or "igdb"), agent_mode ("rules" or "llm"), pricing_provider ("cheapshark"), pricing_currency ("USD"), supported_price_countries:string[], pricing_regions (see P4.3), limitations:string[].
- GET /api/v1/games?q=&theme=&limit=24&offset=0 => {"items":Game[],"total":int}
- GET /api/v1/games/{id} => Game
- GET /api/v1/games/{id}/offers?country=US => OfferResponse (US default, CN native CNY when enabled, see P4.3)
- POST /api/v1/runs body {"query":str,"country":"US"|"CN","budget_minor":int|null,"exclude_owned":bool=true}; optional auth, Idempotency-Key required (UUID-like string).
  response 202 {"id":str,"status":str,"access_token":str|null}
  Anonymous run access uses server-issued opaque token via X-Run-Token header (also for streaming via fetch). No auth token in URL.
- GET /api/v1/runs/{id} => Run, requires session or run capability
- GET /api/v1/runs/{id}/events => SSE event name: progress, result, error, done; each data JSON with sequence id; Last-Event-ID honored.
- POST /api/v1/auth/register {"email","password"} => User; sets HttpOnly session cookie
- POST /api/v1/auth/login {"email","password"} => User; sets cookie
- POST /api/v1/auth/logout => 204
- GET /api/v1/auth/me => User or 401
- GET /api/v1/watchlist => {"items":WatchItem[]}
- POST /api/v1/watchlist {"game_id":str,"target_minor":int|null,"currency":"USD"|"CNY","country":"US"|"CN"} => WatchItem, auth required
- DELETE /api/v1/watchlist/{game_id} => 204, auth required
- POST /api/v1/feedback {"game_id":str,"kind":"like"|"dislike"|"owned"|"exclude"} => 201, auth required; saved preferences affect future runs.
- GET /api/v1/providers/health => status and limitations, no secrets.
No external email delivery in v0.1. Watchlist UI must explicitly say "saved target, notification monitoring not enabled" until permitted integration exists.

## Shapes
Game {
 id:string, steam_app_id:number, title:string, title_zh:string,
 description:string, themes:string[], genres:string[], platforms:string[],
 chinese_support:"verified"|"unknown"|"unsupported", coop:"online"|"local"|"none"|"unknown",
 horror:"yes"|"no"|"unknown", image_url:string, store_url:string,
 evidence: {label:string,url:string,field:string,observed_at:string|null}[],
 metadata_status:"curated"|"provider", estimated_hours:number|null
}
Offer {
 id:string, store:string, price_minor:int, regular_price_minor:int, currency:"USD"|"CNY",
 url:string, country:string, fetched_at:string, source_updated_at:string|null,
 edition:string, activation_status:"unknown"|"verified"|"unsupported",
 eligible_for_best:bool, provider:"cheapshark"|"steam_store",
 edition_scope:"listing"|"app"|"package", package_id:int|null
}
OfferResponse {
 game_id:string, steam_app_id:int, provider:"cheapshark"|"steam_store",
 supported:bool, country:"US"|"CN", currency:"USD"|"CNY"|null,
 offers:Offer[], best_offer_id:string|null, fetched_at:string|null,
 status:"ok"|"partial"|"unsupported"|"unavailable", notices:string[]
}
Recommendation { game:Game, reasons:string[], tradeoffs:string[], score:number, evidence_ids:string[] }
Run {
 id:string,status:"queued"|"running"|"completed"|"partial"|"failed",
 query:string,intent:object,results:Recommendation[],warnings:string[],
 mode:"rules"|"llm",created_at:string,completed_at:string|null
}
User { id:string,email:string }
WatchItem {game:Game,target_minor:int|null,currency:string,country:string,monitoring_status:"not_enabled",created_at:string}

## Provider contract
providers/cheapshark.py defines CheapSharkClient(httpx async client optional), async get_offers(steam_app_id:int,country:str="US")->dict in OfferResponse-compatible format excluding game_id (caller adds).
No API key needed. Only user-triggered calls. Respect 429 Retry-After; bounded timeout; no auto access to redirect links. No bulk price polling.
Unknown activation/edition verification must NOT silently produce a guaranteed eligible best price. Can show observed provider prices with uncertainty.
providers/igdb.py defines optional IGDBClient client-credentials integration with rate limiting, parsing and explicit not_configured outcome; no actual token in repo or logs.
catalog_seed.py defines load_catalog() -> list[dict] matching Game shape; source file data/catalog.json; no invented current prices.
Providers may return error states or raise typed exceptions, coordinate actual names with backend agent.

## UI requirements
Polished Chinese product interface, dark navy/purple plus mint accent, actual screenshot/card images via Steam CDN or clean fallback.
Search and theme chips, editable region/budget, recommendation cards, real price drawer, 3-game comparison, auth, watchlist, owned/like feedback, evidence, error/empty/partial states.
Display data mode and price coverage plainly; no fake live values, fabricated user statistics or claims of active notifications.
Same-origin browser API proxy via Next route handler; server API_INTERNAL_URL default http://127.0.0.1:8000.
Use TanStack Query; no remote font dependency at build; responsive and keyboard accessible.

## Verification
pytest for money/region/DLC/unknown constraints/timeout/auth ownership/idempotency/SSE.
Playwright real frontend+API end-to-end smoke. Contract fixtures in CI, optional small live provider probe separately.
Provider integration failures must not invent data or block core recommendation.
No telemetry token/credential capture; redact cookies and secrets.


## v0.2 recovery extension

Capabilities adds `retrieval_mode:keyword_baseline|bm25|hybrid` (configured),
`embedding_configured:bool`, `catalog_import:operator_cli`, `semantic_catalog_limit:128`.
`catalog_mode` additionally supports `mixed` when provider entries exist. Run intent
records actual `retrieval:keyword_baseline|bm25|hybrid_rrf` and the retrieval text
fingerprint. Existing Game/Run/Recommendation public shapes remain unchanged.
All hard-condition and pricing constraints still apply after retrieval. Downgraded
hybrid requests are partial, not successful semantic runs. Import is CLI-only,
transactional, preview by default, with immutable identities and curated preservation.
See [implementation and boundaries](retrieval-import-v02.md).


## v0.3 extension

GET `/api/v1/retrieval/index` returns typed IndexStatus (no secrets, no probe): status,
active_index_id, generation, document_count, dimensions, catalog_fingerprint,
search_method=exact_cosine, max_documents=5000, provider_probed=false.
Configured retrieval_mode additionally supports `indexed_hybrid`; actual intent may
be `indexed_hybrid_rrf`, with index_id/index_generation/index_dimensions. Downgraded
indexed requests are partial. Public Game/Recommendation shapes are unchanged.
Capabilities includes catalog_collection=review_bundle_cli and mode-dependent semantic bound.
The new index operations are operator CLI only; no unauthenticated write endpoints.
See docs/catalog-index-v03.md for review approval, durable batches, leases and CAS semantics.

## v0.4 durable tasks

`Run.status` adds `cancelled`; `Run` adds `attempt_count:int` and `last_checkpoint:string|null`.
POST `/api/v1/runs/{id}/cancel` returns Run and requires the same ownership proof as reads
plus existing CSRF controls. Terminal cancellation and completion are idempotent, first
terminal commit wins. POST `/runs` admits capacity/idempotency and task/event together.
Capabilities `execution_mode` is `durable_sql_embedded|durable_sql_external`, with
`run_max_attempts`. Queued/running tasks are not failed merely because API restarted.

Migration 0004 adds leases, deadline and shared admission lock. The database is the
queue truth. Stage snapshots are application-level, not LangGraph native checkpoints.
Only safe committed stages resume; budget is refreshed. Interrupted read-only external
calls may repeat. See docs/durable-runs-v04.md for process, retry and privacy boundaries.

## v0.5 query-triggered price alerts

Scheduled `notification_monitoring` remains not_enabled. New capabilities.price_alerts:
mode=own_query_observation, channel=in_app, consent_version=observed-usd-inapp-v1,
automatic_price_polling=false, external_email=false, supported_price_countries=[US].
WatchItem adds `alert:{state:off|armed|pending|notified|failed, version:int,
consent_version:string|null, mode:own_query_observation, automatic_price_polling:false,
external_email:false}`. Saving/changing/deleting a watch never silently consents.

PUT `/watchlist/{game_id}/alert` accepts enabled:boolean, expected_version:int and
explicit consent_version when enabling, returns AlertState; stale CAS commands 409.
POST `/watchlist/{game_id}/check` accepts no client quote, returns OfferResponse plus
alert_evaluation; only this explicit action evaluates the signed-in user's rule.
Ordinary GET /offers remains free of notification side effects.
GET `/notifications?limit=&offset=` returns NotificationList(items,total,unread).
POST `/notifications/{id}/read` returns owner-scoped NotificationItem.
DELETE `/notifications/{id}` deletes only owner history, not the dedupe event.
See docs/price-alerts-v05.md for states, freshness, leases, fixtures and boundaries.


## v0.6 catalog release and measurement

Game adds `aliases:string[]` (default empty, at most 20 printable strings of 1..80
characters). Editorial aliases do not attest official localization. BM25 and
catalog q search include aliases; keyword_baseline is unchanged. Bundled release
is two SHA-256-bound parts, 48 games, preserving original 24-game JSON bytes.

GET `/api/v1/catalog/coverage` returns typed CatalogCoverage with actual stored
counts: total_games, source_linked_games, description_observed,
chinese_interface_verified, online_coop_verified, local_coop_verified,
horror_unknown, with_aliases; automatic_sync=false and notes:string[]. No-store.
Counts are not model availability, full metadata verification or price coverage.

Historical 23-case evaluation defaults to the original data/catalog.json;
40-case v0.6 development challenge binds all 48 complete records and runs
keyword/BM25-no-alias/BM25 ablations offline. Partial positives do not support
precision/recall/nDCG. Ranker-blind review templates remain ungraded; scoring
requires two complete self-attested humans and reports only pooled nDCG.
See docs/catalog-evaluation-v06.md for provenance and all limitations.

## v0.7 Steam discovery directory

Migration 0006 adds `steam_directory_apps`, a singleton durable page cursor/lease,
completed-cycle receipts and derived SQL search columns on `games`. Identity discovery
is separate from recommendation Game: no synthetic descriptions or verified languages.
GET `/catalog/steam/status` returns SteamDirectoryStatus; enabled/configured/heartbeat
and recent completed-cycle time are distinct. Counts are actual SQL counts. No secrets.
GET `/catalog/steam/games?q=&after_appid=&limit=` returns SteamDirectoryPage, ascending
AppID keyset pagination; name-prefix or exact numeric AppID, max100 items. No public writes.
Existing `/games` retains GameList contract, now filters/pages in SQL. The Steam
identity table has no 5,000-record cap; existing metadata/semantic limits remain.
Only explicitly enabled independent `playmatch.steam_worker` consumes the official
GetAppList API. First full, overlapping incremental, periodic full, failure replay,
rate/backoff/budget and token-fenced atomic page commits. Missing in a full scan is
not deletion. See docs/steam-directory-v07.md; no real all-Steam coverage claim until
credentialed deployed traversal has actually completed.

## v0.8 automatic metadata and bounded candidate recall

Migration 0007 adds persistent `metadata_jobs`/scheduler state, auto-source expiry,
blocked eligibility, transactional `game_search_terms` and a search revision.
GET `/api/v1/catalog/enrichment/status` returns `EnrichmentStatus` (read-only,
no-store, no secret): status, enabled/configured/worker_recent, job-state counts,
eligible_metadata, automatic_metadata, last_success/error, request reservation
and budget, refresh interval and retrieval candidate cap. Steam status's
`automatic_metadata_enrichment` now reports a boolean configuration flag, never
successful completion. Capabilities also exposes this explicit feature config.

Optional metadata-enrichment worker performs exact Steam-ID IGDB matching.
Curated/operator records are preserved; only automatic records expire. Successful
metadata and lexical index writes are atomic. Unsupported or ambiguous identities
are not promoted. Source descriptions remain in their original language.

Production recommendation requests no longer load arbitrary-sized complete
corpora: a bounded SQL inverted-index shortlist precedes the existing ranker.
Intent records scope/count/truncation. Small corpora preserve ranking/recovery
behavior. Existing vector limits remain and no global ANN claim is made.
Game payload schema and prior frozen evaluation files are unchanged. See
[metadata-enrichment-v08.md](metadata-enrichment-v08.md) for field evidence,
activation, limits, freshness and fixtures.

## v0.9 P1.3 metadata quality observations

GET `/api/v1/catalog/enrichment/status` additionally exposes typed
`metadata_provider:steam_rawg|steam_store|igdb`, `rawg_configured:boolean`, and
`quality:MetadataQuality`. These provider settings previously existed internally
but were omitted by the response model; they are now exported in OpenAPI and TypeScript.

`quality` contains status (`not_observed|observed`), window_days=30,
window_start_at (UTC epoch), observed_batches, last_observed_at, providers and notes.
Each observed provider (`steam_store|rawg|igdb`) has requests, succeeded, failed,
auth_requests (a subset of requests), duration_ms_total, duration_ms_max,
mean_duration_ms (null without HTTP attempts), accepted/rejected/skipped,
fixed-vocabulary reasons and fields counts. Reasons use `request:<code>` or
`record:<code>`; arbitrary upstream messages and URLs are never retained.

The window includes the current UTC date and 29 preceding dates, attributed by
batch persistence time. Acceptance refers to provider-stage normalization, not
database commits or distinct games. Field coverage uses accepted observations as
the denominator and only attributes fields contributed by that source. Refreshes
are repeated observations. Current eligible catalog counts remain separate.

Migration 0009 adds receipt deduplication and per-day/source aggregates. Recording
is a separate transaction from catalog application, including when the catalog
lease was lost or application rolled back. The existing scheduler row serializes
counter writes without granting catalog ownership. A receipt is committed with its
aggregate atomically. Data retention and receipt deduplication cover 30 UTC dates;
old rows are pruned only on a new observation write. GET performs no cleanup or
provider calls. Forced termination or storage failure may lose unpersisted metrics;
quota reservations are never converted into guessed actual calls.

`python -m playmatch.metadata_worker --health` checks only a recent stored heartbeat,
never provider availability, and performs no migration or ingestion. See
[metadata-quality-v09.md](metadata-quality-v09.md).

## v0.9 P1.4 operator metadata review

This increment adds an operator CLI only. There are no public API, OpenAPI or
TypeScript shape changes. Legacy IGDB bundles and worker `--once` retain their
own entry points. See [operator instructions](metadata-review-v09.md).

* `collect` takes 1–10 unique Steam AppIDs and either synthetic HTTP fixtures
  or explicit live Steam Store (optionally RAWG) access. It never opens the
  catalog. The candidate contains projected provider facts, normalized games,
  source hashes and field evidence, or per-AppID rejection codes. Its collection
  counters never enter worker quality or quota accounting.
* `preview` validates that candidate offline, takes a read-only snapshot of an
  already migrated database and publishes a new review with the candidate,
  operator key, target ID, and an ordered plan. Each item binds its Steam identity
  hash, matching game content, ownership, expiry, blocking and source mappings.
  Only targeted rows matter. Unrelated catalog edits do not invalidate a plan.
* `apply` requires the exact review SHA-256 and key. Both files are closed schema
  version 1, policy `steam-store-rawg-v1`, with distinct kinds
  `playmatch_metadata_candidate` and `playmatch_metadata_review`. The digest covers
  every field except the outer `sha256` in compact, sorted-key UTF-8 Python JSON,
  without ASCII escaping. Duplicate keys and non-finite numbers are invalid.
  Hashes bind a decision, they do not authenticate a source. Re-derive provider
  claims from the recorded inputs before any publication. No network calls.
* Migration 0010 assigns an opaque database target ID, adds targeted lookup
  indexes and isolates operator receipts from legacy imports. Apply serializes
  on metadata state, catalog lock, then ordered Steam identities. It never owns
  a worker claim. Reject a live processing lease on any target, source remaps,
  stale or contradictory observations, a different target or a changed plan.
  Provider rejections and missing identities are explicit skips. A wholly
  rejected batch cannot be applied. Preserve curated and operator-owned games.
  An identical key and digest returns the existing receipt, even after expiry.
* Inserted/updated games retain `provider_auto` ownership. Expiry is anchored
  to observation plus the recorded refresh interval. The same transaction
  publishes games, source rows, lexical postings, search and catalog revisions
  and receipt. Existing vector fingerprint checks still govern compatibility.
  Preserved and unchanged records never refresh expiry. No worker, scheduler,
  sync cursor or P1.3 quality writes are part of this transaction.

## v0.9 P1.5 small-sample acceptance

A batch is an operator or worker unit of 1–10 unique AppIDs. Steam Store full
details are fetched by one paced request per ID. A rejected individual item
does not discard valid peers. A Steam transport or protocol failure stops the
batch. The worker backs off without publishing partial results. It reserves
one unit per selected Steam identity or six with the optional RAWG supplement,
reducing the claim to fit remaining UTC budget. IGDB keeps its prior accounting.

New candidate/review files use schema 2, policy `steam-store-rawg-v2`. The
candidate binds ordered HTTP attempts including source, Steam request AppID,
status and a digest and length only for completely observed response bodies.
No raw HTTP body, credential or request URL is included in the attempt log.
Version 1 files keep their original single-request validation and can still
be previewed, applied or replayed under their original policy. Mixing policies
between a candidate and its enclosing review is invalid.

Sample preparation is isolated from runtime configuration. Only a new SQLite
directory can be initialized. Curated records come from the checksummed release,
additional identities from exact Steam Store featured listings. This sample
does not represent official Web API discovery. Only for this fresh sample,
the target ID is the first 32 hex characters of the canonical SHA-256 of the
manifest excluding target_id, with the random migration ID used as a nonce.
This binds the manifest to the review. Sample verification reads the
persisted receipt and target records offline. Operator approval remains explicit.
No public HTTP contract changes or new database migration are required.

## v0.9 P2 recommendation experiments

* POST /api/v1/runs adds optional parent_run_id, release_player_count,
  rerank and personalize. Boolean switches are strict and default to false.
  Keep the original body hash for plain requests. Personalization requires
  authentication. A continuation is a distinct durable run with a new key.
  Authorize access to its completed or partial parent with the same account
  or anonymous X-Run-Token. Never persist the supplied capability.
* Continuations accept 2–300 characters, at most four turns including the root.
  Inherit country, budget, owned-game policy, existing requirements and excluded
  topics from the server snapshot. Do not accept client history or silently
  remove restrictions. Only an explicit release_player_count can drop a
  previously specified group size. It cannot remove a co-op requirement.
  A new root starts independently. No automatic retries or price checks on
  clarification display. Run.query remains the current turn.
* Run.intent reports turn, clarification (question and options, or null),
  reranker (off or evidence_v1), personalized (actual use) and rerank_pool_size.
  Rank up to 32 eligible results after hard filtering, return at most five for
  budget checks. Exclude profile data from model inputs, events and checkpoints.
  Preserve legacy retrieval and feedback scoring when both switches are off.
* indexed_hybrid with a catalog above the SQL payload cap can merge the
  lexical and exact semantic ID lists before loading bounded game payloads.
  candidate_source=sql_semantic_rrf identifies that path. With no eligible
  rows after hard filters, query_embedded=false and retrieval=hard_filter_only
  distinguish skipping the embedding request from an actual semantic scan. The existing 5,000
  document bound and operator opt-in remain. On an unusable snapshot fall back
  to SQL and BM25 with a partial result. Migration 0011 binds the active
  snapshot to the search revision and checksum manifest. Earlier snapshots
  require reactivation for large catalogs. No new public model endpoints.

## v0.9 P3 offline evaluation contract

- Freeze evals/p3-v1.json before evaluating any P3 ranking. Canonical SHA-256
  covers the protocol, split and query text plus release and development set
  digests. Refuse normalized duplicates, reused development queries, family
  leakage and snapshot drift. Preserve the P2 engine unchanged.
- All 14 discovery prompts are agent-authored in a separate context without
  repository or result access. The first two are calibration, the remaining
  12 are held out. Families are distinct within this set. Topic overlap with
  development remains possible. Never present this as sampled user traffic.
- Two separately shuffled review packs cover every discovery query against
  the entire 48-game release. Pack IDs bind the freeze, slot, ordered review
  content and catalog. No ranks, grades, engine identity or hidden game IDs
  in the forms. Responses must have distinct anonymous IDs, one per slot,
  explicit human attestation and integer grades 0–3 for every opaque pair.
  Identity and independence remain self-attested. Keep filled responses private.
- Until both reviews validate, human metrics are null. Use the mean of the
  two grades. Mean >= 2 is relevant for full-catalog Recall and truncated
  reciprocal rank. nDCG uses gain 2^mean - 1 with log2(rank+1) discount.
  Compute macro averages at 1, 3 and 5 separately per split. Report denominator
  counts. Exclude zero-positive cases for Recall/MRR and zero-IDCG cases for
  nDCG. Empty rankings score zero whenever the denominator is defined.
- Ten separate constraint probes use frozen predicates on all catalog records.
  A result missing required evidence is a violation. Report both violated
  queries / all probes and violating rows / returned rows. Report empty
  output when eligible rows exist separately. Binary eligibility diagnostics
  (3 or 0) cannot substitute for human relevance. Do not tune on these runs.
- Run P2 full/bounded BM25 with/without evidence reranking and optionally
  the pinned local indexed hybrid counterparts. No external requests, account
  history, LLM or personalized ranking. Warm up each case once, measure three
  repetitions, and reject ranking drift. Keep measurements separate from
  reproducible content. Bind each arm to the complete ordered per-query IDs
  by digest. Withhold ranking lists from reviewers. Recompute before scoring.
- No change to the public HTTP API, OpenAPI, database or runtime defaults.

## v0.9 P4.1 single-host operations

- Preserve local defaults, public /api/v1, existing /health and OpenAPI. Internal
  /readyz and /metrics are outside the web proxy and must not be published.
  /readyz uses 200 or 503 for database, migration head, eligible catalog and
  consumer availability. /metrics exports aggregate Prometheus gauges only.
  Never report upstream health from configuration alone.
- Migration 0012 stores expiring persistent recommendation worker heartbeats.
  API startup and the container's own /health cannot depend on a worker whose
  startup already depends on API health. One-shot workers are not long-lived
  consumers. Readiness is a signal, not authorization or an automatic restart.
- Explicit PLAYMATCH_ENV=production requires one canonical HTTPS origin,
  Secure cookies, an external recommendation worker and PostgreSQL with a
  non-development credential. The single-host overlay publishes only TLS,
  proxies same-origin requests to Web and preserves streaming. It must not
  publish the API, the database or a duplicate HTTP listener.
- PostgreSQL backups remain private. Verify archive integrity and restore only
  into a new database. No automatic cutover or overwrite. A successful local
  drill cannot establish deployment, off-site retention, RPO, RTO or uptime.

## v0.9 P4.2 account email and client limits

- Preserve login for existing accounts and the local, mail-disabled default.
  User includes email_verified (false on migration/registration). Capabilities
  includes account_email, disabled or configured. Configuration never asserts
  actual delivery. Price notifications remain in-app only.
- POST /api/v1/auth/email-verification/request (no payload) and /confirm
  ({code}) require the current session. Confirmation returns User.
  POST /api/v1/auth/password-reset/request ({email}) and /confirm
  ({email,code,new_password}) work without login. Requests return 202 {detail}
  regardless of reset account existence. Reset confirmation returns 204, revokes
  all of that user's sessions and challenges and never signs the browser in.
  Verification is explicit, separate from recovery. Both features require opt-in.
- Accept only eight ASCII digits in the request body, ten minutes, one use,
  five guesses per code. Throttle by client and account. Store only keyed
  digests bound to account, purpose and issue. Exclude challenges from backups.
  Never expose secrets or codes via production APIs, links, analytics or logs.
  No external mail in tests. 0013 upgrades existing accounts as unverified.
- In the single-host overlay, replace client-supplied forwarding headers,
  authenticate gateway attribution at Web and API and count each client IP
  separately. Local API uses the direct peer. No change to public probe access.

## v0.9 P4.3 regional observations

- `pricing_regions` maps US and CN to {currency,provider,enabled}. The legacy
  pricing_provider and pricing_currency describe the US default. The top-level
  supported_price_countries contains enabled regions. Nested price_alerts remains
  US-only. Configuration never guarantees upstream availability.
- Bind provider responses to the requested catalog Steam AppID and region.
  US/USD uses CheapShark listings. Enabled CN/CNY uses a single Steam Store
  appdetails request with cc=cn per lookup. Disabled CN returns unsupported
  with null currency. Missing or invalid native amounts never become a free
  listing, a converted price or a quote from another market.
- Steam prices are observations at fetched_at. source_updated_at is unknown.
  Use app scope unless there is evidence of one matching base package. Only
  package scope includes a package_id. Neither scope proves activation rights,
  account eligibility or coverage on the separate 蒸汽平台. Always keep CN
  activation unknown, eligibility false and best_offer_id null.
- User-triggered CN budget checks are bounded, can be incomplete and cannot
  filter candidates by an unverified price. No background queries, notification
  side effects or new alert consent. Keep tests and evaluation offline.

## v0.9 P4.4 regional one-shot alerts

- `price_alerts.consent_versions` maps enabled markets to `observed-usd-inapp-v1`
  and `observed-cny-inapp-v1`. Keep the legacy US `consent_version`. CN is only
  available while Steam CN prices are enabled, including on the worker's API.
  Existing USD consent and ordinary watchlist saves never authorize CN.
- Enroll via PUT /watchlist/{game_id}/alert with region-specific consent and
  expected_version. Disabling remains available when a provider is off. Only
  POST /watchlist/{game_id}/check can check a rule, using server-side watch
  identity, country, target, currency and catalog AppID. Recheck owner, watch
  ID and version after provider HTTP. Preserve one delivery per enrollment.
- CN notifications require a fresh native Steam CNY observation at or below
  the target and a canonical app URL. Include provider, steam_app_id, edition_scope
  and nullable package_id. Historical USD messages default to cheapshark,
  listing scope and null identifiers. Purchase eligibility stays unverified.
  No polling, email, automatic enrollment or notification from passive browsing.

## v0.9 P5 runtime catalog and supported party sizes

- Preserve the 48-game load_release() snapshot and benchmark inputs. Default
  runtime uses a separate pinned 500-game release. An explicit catalog or
  PLAYMATCH_CATALOG_PATH takes precedence. Do not replace user changes, suppressed
  records or provider-managed rows with new seed data on upgrade.
- Game.details is optional for legacy records. When present it provides
  developers and publishers (string arrays), release_date (ISO date or null),
  play_modes (subset of single, online, local) and party_sizes (mode to
  confirmed integer group sizes). Keep coop for legacy clients. Single and
  cooperative modes require dated source evidence with fields single_player,
  coop_online or coop_local. Each list of sizes also needs players_online or
  players_local evidence. Never derive capacity from a co-op or PvP tag.
- Coverage adds single_player_verified and party_size_verified. A title can
  contribute to both online and local totals. Align SQL, vector and final
  filters. Unknown counts do not qualify for a requested party size.
- Snapshot facts retain a source and observation date. No prices, store copy,
  review text or user data in the expansion. Keep the upstream data and
  frozen evaluation data separate from runtime release artifacts.
