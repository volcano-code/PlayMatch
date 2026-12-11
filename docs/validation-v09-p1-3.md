# PlayMatch v0.9 P1.3 validation

Date: 2026-12-11. Base: `cf7e9f65d0f7320a1f36a7e7ff6fe9ec7af27a11`.
Branch: `feat/v09-metadata-quality`, stacked on `feat/v09-multi-source-metadata`.

## Delivered behavior

- Actual per-source HTTP attempts, including IGDB authentication/retry and optional RAWG failure; no conversion of reservation units into claimed actual calls.
- Provider-stage accepted/rejected/skipped outcomes, fixed reason vocabulary and source-specific field coverage. These are processing observations, not distinct games or committed catalog rows.
- Migration0009, atomic observation receipts and daily aggregates, 30 UTC dates of retention, serialized writes and idempotency within the retention window.
- Catalog transactions and quality persistence are separate. Lost catalog leases or failed catalog writes cannot erase already-observed requests or allow stale metadata publication.
- Single-statement quality reads preserve a consistent receipt/counter snapshot under concurrent commits. GET is read-only, never a live upstream probe.
- Typed API/OpenAPI/TypeScript contract, quality UI, truthful empty/error states, existing provider/status wording corrections and worker heartbeat health command.

## Authoring-environment checks

The work was performed in the cloud development workspace, not on the user's PC.

- Ruff check and format passed; `git diff --check` passed.
- Final full Python suite, including the concurrent-read regression: **450 passed in 39.26s**.
- The final quality-specific suite: **23 passed in 1.37s** (overlapping subset). PostgreSQL and browser checks are additionally gated by GitHub CI.
- Provider observation/source/IGDB checks: **38 passed** (overlapping subset, do not add to full-suite counts).
- Frontend unit tests: **27 passed**; TypeScript, format checks and production build passed.
- OpenAPI export matches the application, **28 paths**.
- Frozen 23-case recommendation regression passed; the 40-case catalog report reproduced the checked-in result byte for byte. No labels or baseline evaluation files were changed.
- Configuration-only readiness report passed without provider calls or credentials.

The first full Python run encountered an authoring-environment SOCKS proxy dependency gap (8 failures; missing optional socksio also prevented a stalled-HTTP fixture process from reaching its server). Installing socksio only into this transient test environment resolved it; application dependencies and lockfiles were unchanged.

The authoring environment could not download the pinned Playwright browser (HTTP403), and its system Chromium wrapper had no executable behind it. Browser results are therefore delegated to GitHub-hosted CI rather than claimed from this environment.

## GitHub CI gates

The workflow runs the full Python suite, existing isolated PostgreSQL suites, and a new isolated `metadata_quality_test` database suite. It also runs frontend build/browser flows, default containers, the actual same-origin quality API empty state, and existing worker/notification/catalog fixtures.

Source commit: `019eb38b5699d7eb995d7c4b866a3fa4745a62a8`.
[Push CI run 48794479597](https://github.com/volcano-code/PlayMatch/actions/runs/48794479597) passed all three jobs: Python/PostgreSQL, Web/browser, and container startup.

| Executed gate | Actual result |
| --- | --- |
| Full Python suite | 450 passed in 34.91s |
| Metadata quality on isolated PostgreSQL | 23 passed in 1.33s; overlapping subset, not additional unique tests |
| Frontend unit tests | 27 passed, 0 failed, 0 skipped |
| Playwright browser flows | 27 passed in 43.9s; no failures or retries |
| TypeScript, formatting and production build | Passed |
| Exported OpenAPI | Current, 28 paths |
| PostgreSQL migrations, authentication, events and restart persistence | Passed |
| Same-origin quality status through running containers | Passed; default provider steam_rawg, not_observed, empty providers |
| Existing worker, notification and metadata-to-recommendation container fixtures | Passed; synthetic suppliers, real SQL and HTTP |
| Existing PostgreSQL import/index/queue/notification/Steam/provenance suites and synthetic scale gates | Passed |

The browser checks include a real-backend disabled/unobserved state, synthetic request-versus-budget and field-denominator semantics, read-only refresh failure/recovery, and compatibility with an older API that has no quality field.
The acceptance-record commit changes documentation only. Its automatic checks remain visible in [PR #19](https://github.com/volcano-code/PlayMatch/pull/19); the counts above are tied to the source commit and run explicitly identified here.

## Boundaries

All new supplier tests use explicitly synthetic HTTP fixtures. No live Steam Store, RAWG or IGDB catalog expansion was performed. The default recommendation corpus remains48 games. No independent recommendation-quality gain, live source coverage, production latency percentile, public deployment or exact billing claim is made.

Unpersisted observations can be lost after forced termination or database unavailability. Acceptance is provider-stage validation; catalog application may be preserved, rejected, rolled back or fenced separately. This is a bounded operational report, not a provider invoice or a freshness SLA.
