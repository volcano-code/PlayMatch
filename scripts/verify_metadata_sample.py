#!/usr/bin/env python3
"""Offline verification of an applied sample. Emit a report without titles or descriptions."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/api"))

from playmatch.catalog_collect import write_review  # noqa: E402
from playmatch.review_bundle import ReviewError, read_json  # noqa: E402
from playmatch.sample_report import build_report  # noqa: E402


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, '{"error": "invalid_arguments"}\n')


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--sample-dir", type=Path, required=True)
    parser.add_argument("--review", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.output.name.startswith("sample.db-") and (
            args.output.parent.resolve() == args.sample_dir.resolve()
        ):
            raise ReviewError("invalid_output_path")
        result = build_report(args.sample_dir, read_json(args.review))
        write_review(args.output, result)
    except ReviewError as error:
        code = str(error)
    except FileExistsError:
        code = "output_exists"
    except (ValueError, OSError):
        code = "file_error"
    else:
        print(
            json.dumps(
                {
                    k: result[k]
                    for k in ("mode", "review_sha256", "input_count", "catalog", "providers")
                },
                indent=2,
            )
        )
        return 0
    print(json.dumps({"error": code}), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
