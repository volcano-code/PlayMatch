"""Run P3 ranking experiments in an isolated, single-process offline benchmark."""

import math
import socket
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

from langsmith import tracing_context
from playmatch.candidate_search import catalog_context, indexed_shortlist, shortlist
from playmatch.config import Settings
from playmatch.database import Database
from playmatch.models import GameRecord
from playmatch.semantic_index import build_index, search_index
from playmatch.workflow import build_graph

from scripts.evaluate_p2 import MODEL, REVISION
from scripts.p2_local_encoder import MODEL_SHA256, QUERY_PREFIX, TOKENIZER_SHA256, LocalEncoder

FULL = 256
BOUNDED = 32


@contextmanager
def _offline():
    # This benchmark owns its process during execution. Restore the caller's
    # environment and sockets on failure as well as on normal completion.
    def deny(*args, **kwargs):
        raise RuntimeError("Network access forbidden during offline evaluation")

    with ExitStack() as stack:
        stack.enter_context(
            patch.dict(
                "os.environ",
                {"LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false"},
                clear=True,
            )
        )
        for method in ("connect", "connect_ex", "sendto"):
            stack.enter_context(patch.object(socket.socket, method, deny))
        stack.enter_context(patch.object(socket, "getaddrinfo", deny))
        stack.enter_context(tracing_context(enabled=False))
        yield


class _Meter:
    """Count actual successful model inputs before tokenization and truncation."""

    def __init__(self, encoder):
        self.encoder = encoder
        self.document_embeddings = self.document_characters = 0
        self.query_embeddings = self.query_payload_characters = 0

    def encode_documents(self, texts, timeout):
        vectors = self.encoder.encode_documents(texts, timeout)
        self.document_embeddings += len(texts)
        self.document_characters += sum(map(len, texts))
        return vectors

    def encode(self, texts, timeout):
        if len(texts) != 1:
            raise RuntimeError("Expected a single indexed query")
        vectors = self.encoder.encode(texts, timeout)
        self.query_embeddings += 1
        self.query_payload_characters += len(texts[0])
        return vectors

    def queries(self):
        return {
            "query_embeddings": self.query_embeddings,
            "query_payload_characters": self.query_payload_characters,
            "query_characters": self.query_payload_characters
            + self.query_embeddings * len(QUERY_PREFIX),
        }


def _latency_ms(elapsed_ns):
    samples = sorted(elapsed_ns)
    n = len(samples)
    return {
        "mean": round(sum(samples) / n / 1_000_000, 6),
        "p50": samples[math.ceil(n * 0.50) - 1] / 1_000_000,
        "p95": samples[math.ceil(n * 0.95) - 1] / 1_000_000,
        "max": samples[-1] / 1_000_000,
    }


def _workflow(db, settings, meter, request, feedback):
    """Mirror the worker's SQL catalog selection and graph, without the durable queue."""
    limit = settings.retrieval_candidate_limit
    with db.sessions() as session:
        rows, context = catalog_context(session, limit)

    def candidates(intent, query, exclusions):
        revision = context["revision"]
        if settings.retrieval_mode == "indexed_hybrid" and context["eligible_count"] > limit:
            return indexed_shortlist(
                db, settings, intent, query, exclusions, limit, revision, client=meter
            )
        with db.sessions() as session:
            games, scope = shortlist(session, intent, query, exclusions, limit, revision)
        return games, scope, None

    graph = build_graph(
        settings,
        lambda *_: None,
        catalog_resolver=candidates,
        semantic_resolver=lambda games, query: search_index(
            db, settings, games, query, client=meter
        ),
    )
    return graph.invoke(
        {"request": request, "feedback": feedback, "catalog": rows, "catalog_context": context}
    )


def _check_result(output, settings, rerank, queries):
    intent = output["intent"]
    semantic = settings.retrieval_mode == "indexed_hybrid"
    bounded = settings.retrieval_candidate_limit == BOUNDED
    source = "complete_small_catalog"
    if bounded:
        source = "sql_semantic_rrf" if semantic else "sql_postings"
    retrieval = "indexed_hybrid_rrf" if semantic else "bm25"
    if bounded and semantic and intent.get("query_embedded") is False:
        if intent["candidate_count"] or output["results"]:
            raise RuntimeError("Unexpected results without a semantic scan")
        retrieval = "hard_filter_only"
    if (
        output["mode"] != "rules"
        or intent["country"] != "CN"
        or intent["personalized"]
        or intent["reranker"] != ("evidence_v1" if rerank else "off")
        or intent["candidate_source"] != source
        or intent["retrieval"] != retrieval
        or queries != int(retrieval == "indexed_hybrid_rrf")
    ):
        raise RuntimeError("Unexpected workflow configuration or retrieval fallback")
    ids = [row["game"]["id"] for row in output["results"]]
    if len(ids) > 5 or len(ids) != len(set(ids)):
        raise RuntimeError("Invalid Top 5 from the workflow")
    return ids


def _arm(db, settings, cases, rerank, encoder, repeats, warmups):
    rankings, elapsed = {}, []
    stats = {"candidate_limit": settings.retrieval_candidate_limit}
    for phase, rounds in (("warmup", warmups), ("measured", repeats)):
        meter = _Meter(encoder)
        for _ in range(rounds):
            for case in cases:
                request = {
                    "query": case["query"],
                    "country": "CN",
                    "budget_minor": None,
                    "exclude_owned": True,
                    "rerank": rerank,
                }
                feedback = [
                    {"kind": "exclude", "game_id": key} for key in case.get("forbidden_ids", [])
                ]
                before = meter.query_embeddings
                start = perf_counter_ns()
                output = _workflow(db, settings, meter, request, feedback)
                duration = perf_counter_ns() - start
                if phase == "measured":
                    elapsed.append(duration)
                ids = _check_result(output, settings, rerank, meter.query_embeddings - before)
                if rankings.setdefault(case["id"], ids) != ids:
                    raise RuntimeError("Non-deterministic rankings across runs")
        if meter.document_embeddings:
            raise RuntimeError("Unexpected online document encoding")
        stats[phase] = {"workflow_calls": rounds * len(cases), **meter.queries()}
    stats.update(samples=len(elapsed), latency_ms=_latency_ms(elapsed))
    return rankings, stats


def _prepare_model(db, settings, model_dir, measurements):
    start = perf_counter_ns()
    encoder = LocalEncoder(model_dir)
    measurements["model"] = {
        "load_ms": (perf_counter_ns() - start) / 1_000_000,
        "name": MODEL,
        "revision": REVISION,
        "model_sha256": MODEL_SHA256,
        "tokenizer_sha256": TOKENIZER_SHA256,
        "min_score": settings.semantic_min_score,
    }
    meter = _Meter(encoder)
    start = perf_counter_ns()
    index = build_index(db, settings, activate=True, client=meter)
    measurements["index"] = {
        "build_ms": (perf_counter_ns() - start) / 1_000_000,
        "dimensions": index["dimensions"],
        "document_count": index["document_count"],
        "document_embeddings": meter.document_embeddings,
        "document_characters": meter.document_characters,
    }
    if meter.document_embeddings != index["document_count"] or meter.query_embeddings:
        raise RuntimeError("Unexpected encoding counts during index build")
    return encoder


def run(
    cases: list[dict],
    catalog: list[dict],
    *,
    model_dir: Path | None = None,
    repeats: int = 1,
    warmups: int = 0,
) -> dict:
    """Run complete passes per arm. Only the ordered Top 5 contribute to rankings."""
    if type(repeats) is not int or repeats < 1 or type(warmups) is not int or warmups < 0:
        raise ValueError("Expected positive repeats and nonnegative warmups")
    if not cases or len({case["id"] for case in cases}) != len(cases):
        raise ValueError("Expected nonempty cases with unique IDs")
    if not BOUNDED < len(catalog) <= FULL:
        raise ValueError("The bounded and full arms require 33 to 256 games")

    rankings = {}
    measurements = {
        "case_count": len(cases),
        "repeats": repeats,
        "warmups": warmups,
        "clock": "perf_counter_ns",
        "percentile": "nearest_rank",
        "timing_scope": "catalog_context + build_graph + invoke",
        "network": "blocked",
        "api_cost_usd": 0,
        "cpu_cost_usd": None,
        "electricity_cost_usd": None,
        "model": None,
        "index": None,
        "arms": {},
    }
    with _offline(), TemporaryDirectory(prefix="playmatch-p3-") as directory:
        settings = Settings(
            _env_file=None,
            steam_cn_prices_enabled=False,
            database_url=f"sqlite:///{directory}/benchmark.db",
            embedding_base_url="http://127.0.0.1:9090/v1",
            embedding_model=MODEL,
            embedding_revision=REVISION,
            semantic_min_score=0.65,
        )
        with closing(Database(settings.database_url)) as db:
            db.migrate()
            with db.sessions() as session, session.begin():
                session.add_all(
                    GameRecord(id=g["id"], title=g["title"], payload=g) for g in catalog
                )
            for mode in ("bm25", "indexed_hybrid") if model_dir is not None else ("bm25",):
                settings.retrieval_mode = mode
                encoder = (
                    _prepare_model(db, settings, model_dir, measurements)
                    if mode == "indexed_hybrid"
                    else None
                )
                for scope, limit in (("full", FULL), ("bounded", BOUNDED)):
                    settings.retrieval_candidate_limit = limit
                    for rerank in (False, True):
                        label = f"{scope}_{mode}" + ("_rerank" if rerank else "")
                        rankings[label], measurements["arms"][label] = _arm(
                            db, settings, cases, rerank, encoder, repeats, warmups
                        )
    return {"rankings": rankings, "measurements": measurements}
