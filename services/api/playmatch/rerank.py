"""Optional local ranking over the bounded, already hard-filtered retrieval pool."""

import unicodedata
from collections import Counter

from sqlalchemy import select

from playmatch.candidate_search import eligibility
from playmatch.models import GameRecord
from playmatch.retrieval import document, tokens
from playmatch.run_queue import database_now

MAX_RERANK_POOL = 32
MAX_PROFILE_GAMES = 64
MAX_PROFILE_LABELS = 32
_FACETS = ("themes", "genres")


def _normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _labels(values):
    return {_normalize(v) for v in values if v.strip() and len(v) <= 80}


def _votes(feedback):
    # Only the calling run's owner-scoped feedback is used. An exclusion or
    # contradictory votes cancel the signal, ownership alone is not a vote.
    votes = {}
    for row in feedback:
        key, kind = row["game_id"], row["kind"]
        if kind == "exclude":
            votes[key] = 0
        elif kind in {"like", "dislike"}:
            sign = 1 if kind == "like" else -1
            votes[key] = sign if votes.get(key, sign) == sign else 0
    return {key: sign for key, sign in votes.items() if sign}


def preference_profile(session, feedback) -> dict:
    """Aggregate eligible taxonomy only. Never read feedback from other accounts."""
    votes = _votes(feedback)
    if not votes:
        return {}
    # Feedback has no recency field in the run. Bound the ID predicate *before*
    # SQL and make the sample independent of feedback order.
    ids = sorted(votes)[:MAX_PROFILE_GAMES]
    query = select(GameRecord.id, GameRecord.payload["themes"], GameRecord.payload["genres"]).where(
        GameRecord.id.in_(ids), *eligibility(database_now(session))
    )
    totals = {field: Counter() for field in _FACETS}
    for key, themes, genres in session.execute(query):
        for field, values in (("themes", themes), ("genres", genres)):
            for label in _labels(values or []):
                totals[field][label] += votes[key]
    profile = {}
    for field, counts in totals.items():
        labels = sorted(counts, key=lambda label: (-abs(counts[label]), label))
        values = {label: counts[label] for label in labels[:MAX_PROFILE_LABELS] if counts[label]}
        if values:
            profile[field] = values
    return profile


def _preference(game, facets, votes, profile):
    # A direct judgment takes precedence over similarity (including self-matches).
    if sign := votes.get(game["id"]):
        return (
            (0.10, "你喜欢这款游戏，因此提高了排序分数。")
            if sign > 0
            else (-0.10, "你不喜欢这款游戏，因此降低了排序分数。")
        )
    # Steam also lists genres among themes. Each label contributes at most once.
    shared = {}
    for field in _FACETS:
        counts = profile.get(field, {})
        for label in facets[field]:
            if label in counts:
                shared.setdefault(label, counts[label])
    balance = sum(shared.values())
    if not balance:
        return 0, None
    change = max(-3, min(3, balance)) * 0.02
    direction = "提高" if change > 0 else "降低"
    return change, f"根据你对相近主题或类型的反馈，略微{direction}了排序分数。"


def rerank(
    candidates, intent, query, feedback, profile, *, use_reranker: bool, personalize: bool
) -> tuple[list[dict], dict]:
    """Reorder only existing rows, retaining the base order on ties.

    Evidence bonuses use the top retrieval score as a unit for both BM25 and
    RRF. Preferences are relative to each row's own score, so a weak match
    cannot receive a full-strength boost from an unrelated liked game.
    """
    metadata = {
        "reranker": "evidence_v1" if use_reranker else "off",
        "personalized": False,
        "rerank_pool_size": 0,
    }
    if not (use_reranker or personalize):
        return candidates, metadata

    pool = candidates[:MAX_RERANK_POOL]
    metadata["rerank_pool_size"] = len(pool)
    votes = _votes(feedback) if personalize else {}
    if not pool or not (use_reranker or votes):
        return pool, metadata

    peak = max(0, max(row["score"] for row in pool))
    excluded = _labels(intent.get("excluded_themes", []))
    if intent.get("exclude_horror"):
        excluded.update({"恐怖", "惊吓", "horror", "jump scare"})
    topics = _labels(intent.get("themes", [])) - excluded
    # A rejected synonym can still appear in the raw query (e.g. 战斗 when
    # 动作 is excluded). In that case use only the parsed positive topics.
    query_terms = sorted(topics) if excluded else [query, *intent.get("search_terms", [])]
    terms = set(tokens(" ".join(query_terms)))
    # Generic intent tags must not drown out specific details when RRF
    # compresses the score gap between nearby ranks. Compare the coverage
    # of non-topic terms against the most specific match in this pool.
    details = terms - set(tokens(" ".join(sorted(topics))))
    matches = [terms.intersection(tokens(document(row["game"]))) for row in pool]
    best_detail_count = max(len(match & details) for match in matches)
    name = _normalize(query)
    ranked = []
    for row, matched in zip(pool, matches, strict=True):
        game, base = row["game"], row["score"]
        facets = {field: _labels(game.get(field, [])) for field in _FACETS}
        hits = topics & (facets["themes"] | facets["genres"])
        title = name in {_normalize(game["title"]), _normalize(game["title_zh"])}
        alias = name in _labels(game.get("aliases", []))
        reasons = []
        bonus = 0.0
        if use_reranker and peak > 0:
            if title or alias:
                bonus += 0.35
                reasons.append(
                    "检索词与游戏名称完全匹配。" if title else "检索词与目录别名完全匹配。"
                )
            if hits:
                specificity = (1 + len(matched & details)) / (1 + best_detail_count)
                bonus += 0.20 * len(hits) / len(topics) * specificity
                reasons.append(f"目录标签命中本轮 {len(topics)} 个主题中的 {len(hits)} 个。")
            if matched:
                bonus += 0.10 * len(matched) / len(terms)
                reasons.append(f"目录文字匹配了 {len(matched)} 个检索词。")

        # A filter-only row, pure semantic neighbor or lexical coincidence
        # outside explicit topics cannot move up solely on feedback.
        relevant = title or alias or (hits if topics else matched)
        adjustment = 0.0
        if votes and relevant and base > 0 and row.get("query_score", base) > 0:
            adjustment, reason = _preference(game, facets, votes, profile or {})
            if adjustment:
                reasons.append(reason)
                metadata["personalized"] = True
        if reasons:
            score = round(base + peak * bonus + base * adjustment, 6)
            row = {**row, "score": score, "ranking_reasons": reasons}
        ranked.append(row)

    return sorted(ranked, key=lambda row: -row["score"]), metadata
