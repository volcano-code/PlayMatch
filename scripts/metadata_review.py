#!/usr/bin/env python3
"""Collect one Steam batch, preview it against an existing catalog, or apply a reviewed file."""

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/api"))

from playmatch.catalog_collect import write_review  # noqa: E402
from playmatch.config import Settings  # noqa: E402
from playmatch.metadata_review import apply_review, preview  # noqa: E402
from playmatch.review_bundle import ReviewError, make_candidate, read_json  # noqa: E402
from playmatch.review_collection import collect_batch  # noqa: E402


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # Never echo rejected values (including accidentally pasted credentials).
        self.print_usage(sys.stderr)
        self.exit(2, '{"error": "invalid_arguments"}\n')


def arguments(argv):
    parser = Parser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser(
        "collect", allow_abbrev=False, help="Create a candidate without SQL"
    )
    collect.add_argument(
        "--appid", type=int, required=True, action="append", help="Repeat up to 10 times"
    )
    source = collect.add_mutually_exclusive_group(required=True)
    source.add_argument("--fixture", type=Path, help="Synthetic HTTP responses (offline)")
    source.add_argument("--live", action="store_true", help="Contact Steam Store")
    collect.add_argument("--with-rawg", action="store_true", help="Also contact RAWG in live mode")
    collect.add_argument("--output", type=Path, required=True)
    plan = commands.add_parser(
        "preview", allow_abbrev=False, help="Read-only plan for DATABASE_URL"
    )
    plan.add_argument("candidate", type=Path)
    plan.add_argument("--output", type=Path, required=True)
    apply = commands.add_parser(
        "apply", allow_abbrev=False, help="Commit exactly the approved plan"
    )
    apply.add_argument("review", type=Path)
    apply.add_argument("--confirm-sha256", required=True)
    apply.add_argument("--allow-synthetic", action="store_true", help="Disposable databases only")
    for command in (plan, apply):
        command.add_argument("--key", required=True, help="Unique operator key, not a secret")
    return parser.parse_args(argv)


async def collect(args, settings):
    if args.with_rawg and not args.live:
        raise ReviewError("invalid_arguments")
    fixture = read_json(args.fixture) if args.fixture else None
    key = settings.rawg_api_key.get_secret_value().strip() if args.with_rawg else ""
    if args.with_rawg and not key:
        raise ReviewError("rawg_not_configured")
    attempts = []
    async with asyncio.timeout(90):
        items, observations = await collect_batch(
            args.appid, fixture=fixture, rawg_key=key, attempts=attempts
        )
    return make_candidate(
        items,
        observations,
        attempts=attempts,
        mode="live" if args.live else "synthetic",
        provider="steam_rawg" if "rawg" in observations else "steam_store",
        refresh_seconds=settings.metadata_refresh_seconds,
    )


def execute(args):
    settings = Settings()
    if args.command == "apply":
        review = read_json(args.review)
        if review.get("candidate", {}).get("mode") == "synthetic" and not args.allow_synthetic:
            raise ReviewError("synthetic_requires_opt_in")
        return apply_review(
            settings.database_url, review, key=args.key, confirm_sha256=args.confirm_sha256
        )
    if args.output.exists() or args.output.is_symlink():
        raise ReviewError("output_exists")
    if args.command == "collect":
        document = asyncio.run(collect(args, settings))
        summary = {
            k: document[k] for k in ("mode", "scope", "observations", "expires_at", "sha256")
        }
    else:
        document = preview(settings.database_url, read_json(args.candidate), key=args.key)
        summary = {k: document[k] for k in ("key", "sha256", "target_id", "plan")}
        summary["mode"] = document["candidate"]["mode"]
    write_review(args.output, document)
    return summary


def main(argv=None):
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    args = arguments(argv)
    try:
        result = execute(args)
    except ReviewError as error:
        code = str(error)
    except FileExistsError:
        code = "output_exists"
    except TimeoutError:
        code = "collection_timeout"
    except OSError:
        code = "file_error"
    except Exception:
        # Do not include upstream messages, SQL parameters or config validation input.
        code = "invalid_input_or_configuration"
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(json.dumps({"error": code}), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
