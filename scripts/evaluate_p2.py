"""Offline ablations on the unchanged provisional 40-case development labels."""

import argparse
import json
import socket
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/api"))

from playmatch.benchmark import (  # noqa: E402
    catalog_digest,
    digest,
    score_case,
    summarize_cases,
    validate_dataset,
)
from playmatch.candidate_search import indexed_shortlist, shortlist  # noqa: E402
from playmatch.catalog_seed import load_release  # noqa: E402
from playmatch.config import Settings  # noqa: E402
from playmatch.database import Database  # noqa: E402
from playmatch.models import GameRecord, SearchRevision  # noqa: E402
from playmatch.semantic_index import build_index, search_index  # noqa: E402
from playmatch.workflow import build_graph  # noqa: E402

MODEL = "Xenova/bge-small-zh-v1.5"
REVISION = "75c43b069aac4d136ba6bc1122f995fedcfd2781"


def run_cases(db, dataset, settings, limit, rerank, encoder):
    """Use the same query, feedback exclusions, filters and metrics for every arm."""
    with db.sessions() as session:
        revision = session.get(SearchRevision, 1).revision
    observed = {}

    def candidates(intent, query, feedback):
        if encoder is not None and limit == 32:
            rows, scope, scores = indexed_shortlist(
                db, settings, intent, query, feedback, limit, revision, client=encoder
            )
        else:
            with db.sessions() as session:
                rows, scope = shortlist(session, intent, query, feedback, limit, revision)
            scores = None
        observed["ids"] = {r["id"] for r in rows}
        return rows, scope, scores

    graph = build_graph(
        settings,
        lambda *_: None,
        catalog_resolver=candidates,
        semantic_resolver=lambda rows, query: search_index(
            db, settings, rows, query, client=encoder
        ),
    )
    results = []
    for case in dataset.cases:
        output = graph.invoke(
            {
                "request": {
                    "query": case.query,
                    "country": "CN",
                    "budget_minor": None,
                    "exclude_owned": True,
                    "rerank": rerank,
                },
                "catalog": [],
                "feedback": [{"game_id": key, "kind": "exclude"} for key in case.forbidden_ids],
            }
        )
        intent = output["intent"]
        if (
            encoder is not None
            and intent.get("query_embedded", True)
            and intent.get("retrieval") != "indexed_hybrid_rrf"
        ):
            raise RuntimeError("Do not count fallback results as a semantic experiment")
        if intent["reranker"] != ("evidence_v1" if rerank else "off"):
            raise RuntimeError("Wrong ranker")
        results.append(
            {
                **score_case(case, output),
                "candidate_count": len(observed["ids"]),
                "candidate_hit": bool(observed["ids"].intersection(case.relevant_ids))
                if case.relevant_ids
                else None,
                "embedded": encoder is not None and intent.get("query_embedded", True),
            }
        )
    summary = summarize_cases(results)["summary"]
    return {
        **summary,
        "candidate_limit": limit,
        "max_candidates": max(r["candidate_count"] for r in results),
        "candidate_hit_count": sum(bool(r["candidate_hit"]) for r in results),
        "query_embeddings": sum(r["embedded"] for r in results),
        "violations": {r["id"]: r["hard_violations"] for r in results if r["hard_violations"]},
        "ranked_ids": {r["id"]: r["ranked_ids"] for r in results},
    }


def evaluate(db, raw, catalog, encoder=None):
    dataset = validate_dataset(raw, catalog)
    db.migrate()
    with db.sessions() as session, session.begin():
        session.add_all(GameRecord(id=g["id"], title=g["title"], payload=g) for g in catalog)
    arms = {}
    for use_model in [False, True] if encoder is not None else [False]:
        mode = "indexed_hybrid" if use_model else "bm25"
        settings = Settings(
            _env_file=None,
            steam_cn_prices_enabled=False,
            llm_api_key="",
            llm_model="",
            retrieval_mode=mode,
            embedding_base_url="http://127.0.0.1:9090/v1",
            embedding_api_key="",
            embedding_model=MODEL,
            embedding_revision=REVISION,
            semantic_min_score=0.65,
        )
        if use_model:
            build_index(db, settings, activate=True, client=encoder)
        for name, limit in (("full", 256), ("bounded", 32)):
            for enabled in (False, True):
                label = f"{name}_{mode}" + ("_rerank" if enabled else "")
                arms[label] = run_cases(
                    db,
                    dataset,
                    settings.model_copy(update={"retrieval_candidate_limit": limit}),
                    limit,
                    enabled,
                    encoder if use_model else None,
                )
    return {
        "schema_version": 1,
        "dataset_sha256": digest(raw),
        "catalog_sha256": catalog_digest(catalog),
        "catalog_size": len(catalog),
        "label_origin": dataset.label_origin,
        "independent_human_review": False,
        "network": "blocked",
        "personalization": False,
        "quality_gate": "hard_constraints_only",
        "limitations": [
            "Provisional partial labels. Unjudged games are not negatives.",
            "No independent recall, nDCG, satisfaction or production latency estimate.",
            "32 candidates over 48 games exercises truncation on a small release.",
        ],
        "model": None
        if encoder is None
        else {
            "name": MODEL,
            "revision": REVISION,
            "artifact": "model_quantized.onnx",
            "document_embeddings": len(catalog),
            "min_score": 0.65,
        },
        "arms": arms,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model-dir", type=Path, help="Optional local tokenizer.json and model_quantized.onnx"
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--check-against", type=Path, help="Check all executed arms against a stored report"
    )
    args = parser.parse_args()
    raw = json.loads((ROOT / "evals/catalog-challenge-v06.json").read_text())
    with (
        patch.object(
            socket.socket,
            "connect",
            side_effect=AssertionError("Offline benchmark network forbidden"),
        ),
        patch.dict("os.environ", {"LANGCHAIN_TRACING_V2": "false", "LANGSMITH_TRACING": "false"}),
        TemporaryDirectory() as work,
        closing(Database(f"sqlite:///{work}/eval.db")) as db,
    ):
        encoder = None
        if args.model_dir:
            from p2_local_encoder import LocalEncoder

            encoder = LocalEncoder(args.model_dir)
        report = evaluate(db, raw, load_release(), encoder)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    for label, row in report["arms"].items():
        print(
            label,
            {
                k: row[k]
                for k in (
                    "candidate_hit_count",
                    "hit_at_1_count",
                    "hit_at_5_count",
                    "mrr_at_5",
                    "hard_violation_cases",
                    "query_embeddings",
                )
            },
        )
    if args.check_against:
        expected = json.loads(args.check_against.read_text())
        if encoder is None:
            expected["model"] = None
            expected["arms"] = {k: v for k, v in expected["arms"].items() if "_bm25" in k}
        if report != expected:
            raise SystemExit(f"P2 evaluation differs from {args.check_against}")
    return int(any(row["hard_violation_cases"] for row in report["arms"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
