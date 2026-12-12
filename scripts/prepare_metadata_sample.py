#!/usr/bin/env python3
"""Prepare a new, isolated SQLite sample. DATABASE_URL and sync credentials are ignored."""

import argparse
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/api"))

from playmatch.sample_catalog import SampleError, prepare_sample  # noqa: E402


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, '{"error": "invalid_arguments"}\n')


def main(argv=None):
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--output-dir", required=True, type=Path, help="Must not already exist")
    parser.add_argument(
        "--appid", type=int, required=True, action="append", help="Repeat up to 10 times"
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true", help="Query Steam Store featured if needed")
    mode.add_argument("--fixture", type=Path, help="Offline featured response JSON")
    args = parser.parse_args(argv)
    try:
        report = prepare_sample(args.output_dir, args.appid, live=args.live, fixture=args.fixture)
    except SampleError as error:
        code = str(error)
    except Exception:
        code = "sample_unavailable"
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    print(json.dumps({"error": code}), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
