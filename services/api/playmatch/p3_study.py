"""Locked P3 inputs and objective catalog checks, independent of intent parsing."""

import unicodedata
from collections import Counter

from playmatch.benchmark import catalog_digest, digest
from playmatch.p3_metrics import score_rankings

FREEZE_SHA256 = "9d03a2fcb4ac384c74be1573dfd457b58979f3dd2fb0a9ad17a1e479742f0e96"
DEVELOPMENT_FILES = ("rules-dev-v1.json", "catalog-challenge-v06.json")
BM25_ARMS = ("full_bm25", "full_bm25_rerank", "bounded_bm25", "bounded_bm25_rerank")
ALL_ARMS = (*BM25_ARMS, *(a.replace("bm25", "indexed_hybrid") for a in BM25_ARMS))


def _normalized(text):
    return "".join(ch for ch in unicodedata.normalize("NFKC", text).casefold() if ch.isalnum())


def check_separation(cases, development):
    """Reject literal reuse and family leakage. This cannot detect semantic paraphrases."""
    seen = {
        _normalized(case["query"]) for dataset in development.values() for case in dataset["cases"]
    }
    families = {
        _normalized(case["family"])
        for dataset in development.values()
        for case in dataset["cases"]
        if case.get("family")
    }
    ids = set()
    for case in cases:
        query, family = _normalized(case["query"]), _normalized(case["family"])
        if not query or query in seen:
            raise ValueError("Empty or reused query")
        if not family or family in families or case["id"] in ids:
            raise ValueError("Duplicate family or case ID")
        seen.add(query)
        families.add(family)
        ids.add(case["id"])


def verify_freeze(frozen, catalog, development):
    # Require an explicit new version for future re-sampling, even if a caller
    # updates the development or catalog digests inside the query file.
    if digest(frozen) != FREEZE_SHA256:
        raise ValueError("P3 query or protocol drift")
    if frozen["catalog_sha256"] != catalog_digest(catalog):
        raise ValueError("P3 requires the original catalog")
    if frozen["development_sha256"] != {k: digest(v) for k, v in development.items()}:
        raise ValueError("Development datasets changed")
    check_separation(frozen["cases"], development)
    game_ids = {game["id"] for game in catalog}
    for case in frozen["cases"]:
        if set(case.get("forbidden_ids", [])) - game_ids:
            raise ValueError("Unknown exclusion")


def _failures(case, game):
    """Evaluate only explicit requirements fixed before retrieval, never predicted intent."""
    req = case["requirements"]
    failures = []
    observed = {e["field"] for e in game["evidence"] if e.get("observed_at")}
    if game["id"] in case.get("forbidden_ids", []):
        failures.append("excluded_id")
    if req.get("platform", "PC") not in game["platforms"]:
        failures.append("platform")
    if set(req.get("excluded_themes", [])) & set(game["themes"]):
        failures.append("excluded_theme")
    for field in ("chinese_support", "coop", "horror"):
        if field in req and (game[field] != req[field] or field not in observed):
            failures.append(field)
    if req.get("single_player") and "single_player" not in observed:
        failures.append("single_player")
    if "players" in req:
        # The fixed release contains no capacity field. Co-op alone is insufficient.
        failures.append("unverified_player_count")
    return failures


def _constraints(probes, catalog, rankings):
    reasons = {c["id"]: {g["id"]: _failures(c, g) for g in catalog} for c in probes}
    grades = {
        key: {game_id: 0 if issues else 3 for game_id, issues in rows.items()}
        for key, rows in reasons.items()
    }
    results = score_rankings(probes, catalog, grades, rankings)
    diagnostics = {}
    for arm, orders in rankings.items():
        counts = results["arms"][arm]
        returned = violations = violated = 0
        rows = {}
        for case_id, ranking in orders.items():
            n = counts["cases"][case_id]["positive_count"]
            failed = [reasons[case_id][g] for g in ranking if reasons[case_id][g]]
            returned += len(ranking)
            violations += len(failed)
            violated += bool(failed)
            rows[case_id] = {
                "eligible": n,
                "returned": len(ranking),
                "violating_results": len(failed),
                "failure_counts": dict(Counter(reason for issues in failed for reason in issues)),
            }
        diagnostics[arm] = {
            "query_count": len(probes),
            "violated_queries": violated,
            "violation_rate": violated / len(probes),
            "returned": returned,
            "violating_results": violations,
            "result_violation_rate": violations / returned if returned else None,
            "empty_despite_eligible": [
                key for key, row in rows.items() if row["eligible"] and not row["returned"]
            ],
            "cases": rows,
            "binary_eligibility_only": counts["overall"],
        }
    return diagnostics


def subset(cases, rankings):
    return {arm: {c["id"]: rows[c["id"]] for c in cases} for arm, rows in rankings.items()}


def report(frozen, catalog, rankings, *, with_model):
    """Publish coverage and commitments, never release a rank list in a blind sheet."""
    if set(rankings) != set(ALL_ARMS if with_model else BM25_ARMS):
        raise ValueError("Unexpected ranking arms")
    cases = frozen["cases"]
    ids = {c["id"] for c in cases}
    known = {g["id"] for g in catalog}
    for orders in rankings.values():
        if set(orders) != ids:
            raise ValueError("Incomplete rankings")
        for rows in orders.values():
            if (
                not isinstance(rows, list)
                or len(rows) > 5
                or any(not isinstance(g, str) or g not in known for g in rows)
                or len(set(rows)) != len(rows)
            ):
                raise ValueError("Invalid top five")
    probes = [c for c in cases if c["kind"] == "constraint"]
    constraints = _constraints(probes, catalog, subset(probes, rankings))
    arms = {}
    for arm, orders in rankings.items():
        coverage = {}
        for split in ("calibration", "holdout"):
            sizes = [
                len(orders[c["id"]])
                for c in cases
                if c["kind"] == "discovery" and c["split"] == split
            ]
            coverage[split] = {
                "queries": len(sizes),
                "empty": sizes.count(0),
                "returned": sum(sizes),
            }
        arms[arm] = {
            "rankings_sha256": digest(orders),
            "discovery_coverage": coverage,
            "constraints": constraints[arm],
        }
    return {
        "schema_version": 1,
        "freeze_sha256": FREEZE_SHA256,
        "catalog_sha256": frozen["catalog_sha256"],
        "catalog_size": len(catalog),
        "discovery_origin": frozen["discovery_origin"],
        "review_status": "awaiting_two_complete_human_reviews",
        "human_relevance": None,
        "arms": arms,
    }


def check_reference(actual, expected):
    """A four-arm offline run can be verified against the frozen eight-arm reference."""
    if set(expected["arms"]) != set(ALL_ARMS):
        raise ValueError("Missing reference arms")
    selected = {key: expected["arms"][key] for key in actual["arms"]}
    if digest(actual) != digest({**expected, "arms": selected}):
        raise ValueError("Rankings or deterministic diagnostics differ from the P3 baseline")
