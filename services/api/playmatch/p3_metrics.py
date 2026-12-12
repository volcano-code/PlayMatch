"""Full-catalog grading and cutoff metrics for the frozen P3 evaluation.

The pack digest binds content, not reviewer identity. Reject duplicate JSON
keys at the file boundary, before passing ordinary dictionaries here.
"""

import math
import re

from playmatch.benchmark import digest

CUTOFFS = (1, 3, 5)
POSITIVE_THRESHOLD = 2
_REVIEW_FIELDS = {"schema_version", "pack_id", "slot", "reviewer_id", "human_attested", "grades"}
_REVIEWER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{2,31}")


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _index(records):
    if not isinstance(records, list) or not records:
        raise ValueError("Expected a nonempty list of records")
    by_id = {}
    for record in records:
        if not isinstance(record, dict) or not _text(record.get("id")) or record["id"] in by_id:
            raise ValueError("Missing or duplicate record ID")
        by_id[record["id"]] = record
    return dict(sorted(by_id.items()))


def _shuffle(ids, seed, slot):
    # A hash permutation is stable across Python versions and input orders.
    def order(label):
        return sorted(ids, key=lambda key: digest([seed, label, key]))

    result = order(slot)
    if slot == "B" and result == order("A"):
        # Ensure distinct orders even on small diagnostic catalogs.
        result = result[1:] + result[:1]
    return result


def _pack(cases, catalog, freeze_sha256, slot):
    if (
        slot not in ("A", "B")
        or not isinstance(freeze_sha256, str)
        or not re.fullmatch(r"[a-f0-9]{64}", freeze_sha256)
    ):
        raise ValueError("Invalid slot or freeze digest")
    questions, games = _index(cases), _index(catalog)
    for game in games.values():
        if not all(isinstance(game.get(k), str) for k in ("title", "title_zh", "description")):
            raise ValueError("Invalid candidate text")
        for field in ("themes", "genres"):
            if not isinstance(game.get(field), list) or not all(map(_text, game[field])):
                raise ValueError("Invalid candidate labels")

    tasks, key = [], {}
    for case_id in _shuffle(questions, ["tasks", freeze_sha256], slot):
        case = questions[case_id]
        if (
            case.get("kind") != "discovery"
            or case.get("split") not in ("calibration", "holdout")
            or not _text(case.get("query"))
            or not _text(case.get("family"))
        ):
            raise ValueError("Expected a discovery case with query, family and split")
        candidates = []
        for game_id in _shuffle(games, ["order", freeze_sha256, case_id], slot):
            token = digest(["candidate", freeze_sha256, slot, case_id, game_id])[:24]
            if token in key:
                raise ValueError("Candidate token collision")
            key[token] = (case_id, game_id)
            game = games[game_id]
            candidates.append(
                {
                    "candidate_id": token,
                    "title": game["title"],
                    "title_zh": game["title_zh"],
                    "description": game["description"],
                    "themes": list(game["themes"]),
                    "genres": list(game["genres"]),
                }
            )
        tasks.append({"query": case["query"], "candidates": candidates})
    body = {"schema_version": 1, "slot": slot, "tasks": tasks}
    # Bind the hidden split assignment and full catalog as well as the visible sheet.
    body["pack_id"] = digest([freeze_sha256, list(questions.values()), list(games.values()), body])
    return body, key


def make_pack(cases: list[dict], catalog: list[dict], freeze_sha256: str, slot: str) -> dict:
    """Export a ranker-blind sheet. The lookup key stays inside the scorer."""
    pack, _ = _pack(cases, catalog, freeze_sha256, slot)
    return pack


def _case_metrics(split, grades, ranking):
    positives = {key for key, grade in grades.items() if grade >= POSITIVE_THRESHOLD}
    ideal = sorted(grades.values(), reverse=True)
    row = {"split": split, "positive_count": len(positives), "result_count": len(ranking)}

    def gain(grade):
        # Preserve small positive fractional grades when 2**grade rounds to 1.
        return math.expm1(grade * math.log(2)) if grade < 1 else 2**grade - 1

    def dcg(values):
        return math.fsum(gain(grade) / math.log2(i + 2) for i, grade in enumerate(values))

    for k in CUTOFFS:
        top = ranking[:k]
        hits = [rank for rank, game in enumerate(top, 1) if game in positives]
        reciprocal = 1 / hits[0] if hits else 0.0
        idcg = dcg(ideal[:k])
        row[f"recall_at_{k}"] = len(hits) / len(positives) if positives else None
        row[f"mrr_at_{k}"] = reciprocal if positives else None
        row[f"ndcg_at_{k}"] = dcg(grades[game] for game in top) / idcg if idcg else None
    return row


def _summary(rows):
    result = {
        "case_count": len(rows),
        "positive_case_count": sum(row["positive_count"] > 0 for row in rows),
        "nonzero_gain_case_count": sum(row["ndcg_at_1"] is not None for row in rows),
        "empty_result_count": sum(row["result_count"] == 0 for row in rows),
    }
    for k in CUTOFFS:
        for metric in ("recall", "mrr", "ndcg"):
            key = f"{metric}_at_{k}"
            values = [row[key] for row in rows if row[key] is not None]
            result[key] = math.fsum(values) / len(values) if values else None
    return result


def score_rankings(cases: list[dict], catalog: list[dict], grades: dict, rankings: dict) -> dict:
    """Score complete per-query grades. A defined metric is zero on an empty list."""
    questions, games = _index(cases), _index(catalog)
    if not all(_text(case.get("split")) for case in questions.values()):
        raise ValueError("Missing evaluation split")
    if not isinstance(grades, dict) or grades.keys() != questions.keys():
        raise ValueError("Grade case coverage mismatch")
    for labels in grades.values():
        if not isinstance(labels, dict) or labels.keys() != games.keys():
            raise ValueError("Every case requires full-catalog grades")
        if any(type(g) not in (int, float) or not 0 <= g <= 3 for g in labels.values()):
            raise ValueError("Expected finite numeric grades within 0..3")
    if not isinstance(rankings, dict) or not rankings or not all(map(_text, rankings)):
        raise ValueError("Expected named ranking arms")

    arms = {}
    for arm, orders in rankings.items():
        if not isinstance(orders, dict) or orders.keys() != questions.keys():
            raise ValueError("Ranking case coverage mismatch")
        rows, groups = {}, {}
        for key, case in questions.items():
            order = orders[key]
            if (
                not isinstance(order, list)
                or any(not isinstance(g, str) or g not in games for g in order)
                or len(set(order)) != len(order)
            ):
                raise ValueError("Expected a ranking of distinct catalog IDs")
            rows[key] = _case_metrics(case["split"], grades[key], order)
            groups.setdefault(case["split"], []).append(rows[key])
        arms[arm] = {
            "overall": _summary(rows.values()),
            "by_split": {name: _summary(group) for name, group in groups.items()},
            "cases": rows,
        }
    return {
        "cutoffs": list(CUTOFFS),
        "positive_threshold": POSITIVE_THRESHOLD,
        "catalog_size": len(games),
        "arms": arms,
    }


def _judgments(cases, catalog, freeze_sha256, reviews):
    """Align separate blinded tokens before averaging two self-attested sheets."""
    if not isinstance(reviews, list) or len(reviews) != 2:
        raise ValueError("Exactly two complete reviews are required")
    reviewers, sheets = set(), {}
    for review in reviews:
        if not isinstance(review, dict) or review.keys() != _REVIEW_FIELDS:
            raise ValueError("Invalid review fields")
        name, slot = review["reviewer_id"], review["slot"]
        if (
            type(review["schema_version"]) is not int
            or review["schema_version"] != 1
            or review["human_attested"] is not True
            or not isinstance(name, str)
            or not _REVIEWER.fullmatch(name)
            or name.casefold() in reviewers
            or slot not in ("A", "B")
            or slot in sheets
        ):
            raise ValueError("Require distinct reviewers and slots with human attestation")
        reviewers.add(name.casefold())
        pack, key = _pack(cases, catalog, freeze_sha256, slot)
        labels = review["grades"]
        if review["pack_id"] != pack["pack_id"]:
            raise ValueError("Review pack mismatch")
        if not isinstance(labels, dict) or labels.keys() != key.keys():
            raise ValueError("Incomplete or unexpected candidate tokens")
        if any(type(g) is not int or not 0 <= g <= 3 for g in labels.values()):
            raise ValueError("Each review grade must be an integer within 0..3")
        sheets[slot] = {pair: labels[token] for token, pair in key.items()}

    means = {}
    differences, threshold_disagreements = [], 0
    for (case, game), left in sheets["A"].items():
        right = sheets["B"][case, game]
        means.setdefault(case, {})[game] = (left + right) / 2
        differences.append(abs(left - right))
        threshold_disagreements += (left >= POSITIVE_THRESHOLD) != (right >= POSITIVE_THRESHOLD)
    count, matches = len(differences), differences.count(0)
    return means, {
        "pair_count": count,
        "exact_match_count": matches,
        "exact_match_rate": matches / count,
        "disagreement_count": count - matches,
        "mean_absolute_difference": sum(differences) / count,
        "threshold_disagreement_count": threshold_disagreements,
    }


def validate_reviews(
    cases: list[dict], catalog: list[dict], freeze_sha256: str, reviews: list[dict]
) -> None:
    """Reject invalid sheets before running any model or ranking arm."""
    _judgments(cases, catalog, freeze_sha256, reviews)


def score_reviews(
    cases: list[dict], catalog: list[dict], freeze_sha256: str, reviews: list[dict], rankings: dict
) -> dict:
    means, agreement = _judgments(cases, catalog, freeze_sha256, reviews)
    return {
        **score_rankings(cases, catalog, means, rankings),
        "freeze_sha256": freeze_sha256,
        "reviewer_count": 2,
        "human_attested": True,
        "identity_verified": False,
        "agreement": agreement,
    }
