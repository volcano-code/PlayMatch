"""Opt-in metadata enrichment worker. Credentials stay server-side and are never logged."""

import argparse
import asyncio
import logging

from sqlalchemy.exc import SQLAlchemyError

from playmatch.config import Settings
from playmatch.database import Database
from playmatch.metadata_enrichment import LEASE_SECONDS, EnrichmentLeaseLost, MetadataEnricher
from playmatch.models import EnrichmentState
from playmatch.providers.igdb import IGDBClient
from playmatch.providers.metadata_sources import IGDBMetadataProvider, SteamRawgMetadataProvider
from playmatch.run_queue import database_now


def check_health(settings) -> bool:
    """Read only a recent database heartbeat; never claim that a provider is reachable."""
    if not settings.metadata_enrichment_enabled or not settings.metadata_configured:
        return False
    db = Database(settings.database_url)
    try:
        with db.sessions() as session:
            state = session.get(EnrichmentState, 1)
            now = database_now(session)
            return bool(
                state
                and state.heartbeat_at is not None
                and 0 <= now - state.heartbeat_at < LEASE_SECONDS * 2
            )
    except SQLAlchemyError:
        return False
    finally:
        db.close()


async def run(settings, once):
    db = Database(settings.database_url)
    try:
        if settings.metadata_provider == "igdb":
            async with IGDBClient(
                client_id=settings.igdb_client_id,
                client_secret=settings.igdb_client_secret,
            ) as client:
                provider = IGDBMetadataProvider(client)
                worker = MetadataEnricher(db, settings, provider)
                await _run_worker(worker, once)
        else:
            rawg_key = (
                settings.rawg_api_key.get_secret_value()
                if settings.metadata_provider == "steam_rawg"
                else ""
            )
            async with SteamRawgMetadataProvider(rawg_api_key=rawg_key) as provider:
                worker = MetadataEnricher(db, settings, provider)
                await _run_worker(worker, once)
    finally:
        db.close()


async def _run_worker(worker, once):
    while True:
        try:
            await worker.tick()
        except (SQLAlchemyError, EnrichmentLeaseLost):
            logging.warning("metadata_iteration_unavailable")
        if once:
            break
        await asyncio.sleep(2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--once", action="store_true", help="Process one due batch; never bypass quotas"
    )
    mode.add_argument(
        "--health", action="store_true", help="Read recent worker heartbeat, not upstream health"
    )
    args = parser.parse_args()
    settings = Settings()
    if args.health:
        return 0 if check_health(settings) else 1
    if not settings.metadata_enrichment_enabled or not settings.metadata_configured:
        parser.exit(2, "Metadata enrichment disabled or provider credentials missing.\n")
    try:
        asyncio.run(run(settings, args.once))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
