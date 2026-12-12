#!/usr/bin/env python3
"""Prepare blind P3 forms, measure the frozen baseline or score two complete reviews."""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "services/api"), str(ROOT)]

from playmatch.benchmark import digest  # noqa: E402
from playmatch.catalog_seed import load_release  # noqa: E402
from playmatch.p3_metrics import make_pack, score_reviews, validate_reviews  # noqa: E402
from playmatch.p3_study import (  # noqa: E402
    DEVELOPMENT_FILES,
    FREEZE_SHA256,
    check_reference,
    report,
    subset,
    verify_freeze,
)

from scripts.p3_runner import run  # noqa: E402

EVALS = ROOT / "evals"
TEMPLATE = ROOT / "scripts/p3_reviewer.html"
MARKER = "__PLAYMATCH_REVIEW_PACK__"
REFERENCE_SHA256 = "4f8543f6147d583696bd6c7c2c9e1a25c21d68d445618f19cb5d856b1f8f1f6b"


def _object(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError("Duplicate JSON key")
        row[key] = value
    return row


def _reject_number(_):
    raise ValueError("Only finite integer values are accepted in a review")


def read_json(path, *, review=False):
    with path.open("rb") as stream:
        data = stream.read(2_000_001)
    if len(data) > 2_000_000:
        raise ValueError("Input exceeds 2 MB")
    try:
        return json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_object,
            parse_constant=_reject_number,
            parse_float=_reject_number if review else float,
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Invalid JSON input") from exc


def load_inputs():
    frozen = read_json(EVALS / "p3-v1.json")
    catalog = load_release()
    verify_freeze(frozen, catalog, {key: read_json(EVALS / key) for key in DEVELOPMENT_FILES})
    return frozen, catalog


def render(pack):
    template = TEMPLATE.read_text(encoding="utf-8")
    if template.count(MARKER) != 1:
        raise ValueError("Review template must contain exactly one data slot")
    # Never allow text, including </script>, to alter the enclosing HTML.
    encoded = json.dumps(pack, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return template.replace(MARKER, encoded.replace("<", "\\u003c"))


def _write(directory, files):
    directory.mkdir(parents=True, exist_ok=False, mode=0o700)
    for name, content in files.items():
        with (directory / name).open("x", encoding="utf-8") as handle:
            if isinstance(content, str):
                handle.write(content)
            else:
                json.dump(content, handle, ensure_ascii=False, allow_nan=False, indent=2)
                handle.write("\n")


def execute(args):
    if args.directory.exists():
        raise ValueError("Output directory exists. Choose a new directory")
    frozen, catalog = load_inputs()
    discovery = [c for c in frozen["cases"] if c["kind"] == "discovery"]
    if args.command == "prepare":
        forms = {
            f"review-{slot}.html": render(make_pack(discovery, catalog, FREEZE_SHA256, slot))
            for slot in ("A", "B")
        }
        _write(args.directory, forms)
        print(f"Two ungraded offline forms, {len(discovery) * len(catalog)} pairs per reviewer.")
        return 0

    if args.command == "score":
        reviews = [read_json(path, review=True) for path in args.reviews]
        validate_reviews(discovery, catalog, FREEZE_SHA256, reviews)

    protocol = frozen["protocol"]
    result = run(
        frozen["cases"],
        catalog,
        model_dir=args.model_dir,
        repeats=protocol["repeats"],
        warmups=protocol["warmups"],
    )
    rankings = result["rankings"]
    baseline = report(frozen, catalog, rankings, with_model=args.model_dir is not None)
    if args.command == "score" or args.check:
        expected = read_json(EVALS / "p3-baseline.json")
        if digest(expected) != REFERENCE_SHA256:
            raise ValueError("Unexpected P3 reference digest")
        check_reference(baseline, expected)
    measurement = {
        "schema_version": 1,
        "freeze_sha256": FREEZE_SHA256,
        "baseline_sha256": digest(baseline),
        **result["measurements"],
    }
    if args.command == "score":
        baseline["human_relevance"] = score_reviews(
            discovery, catalog, FREEZE_SHA256, reviews, subset(discovery, rankings)
        )
        baseline["review_status"] = "two_self_attested_humans_not_independently_verified"
        measurement["scored_report_sha256"] = digest(baseline)
    _write(args.directory, {"report.json": baseline, "measurements.json": measurement})
    print("Review status", baseline["review_status"])
    failed = False
    for arm, data in baseline["arms"].items():
        checks = data["constraints"]
        p95 = measurement["arms"][arm]["latency_ms"]["p95"]
        print(
            arm,
            f"violations {checks['violated_queries']}/{checks['query_count']},",
            f"empty despite eligible {len(checks['empty_despite_eligible'])},",
            f"p95 {p95:.2f} ms",
        )
        failed |= checks["violated_queries"] > 0
    return int(failed)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("prepare", "run", "score"):
        command = sub.add_parser(name)
        command.add_argument("--directory", type=Path, required=True, help="Fresh output directory")
        if name != "prepare":
            command.add_argument("--model-dir", type=Path, help="Pinned local P2 ONNX files")
        if name == "run":
            command.add_argument(
                "--check", action="store_true", help="Compare deterministic results"
            )
        if name == "score":
            command.add_argument("--reviews", type=Path, nargs=2, required=True)
    try:
        return execute(parser.parse_args(argv))
    except (OSError, ImportError):
        print("Check file access, model files and optional dependencies.", file=sys.stderr)
    except (ValueError, RuntimeError) as error:
        print(f"Evaluation rejected. {error}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
