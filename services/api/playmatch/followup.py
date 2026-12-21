"""Explicit, bounded refinements to a run. No client-supplied transcript."""

import re

from fastapi import HTTPException

from playmatch.models import RunRecord
from playmatch.schemas import RunInput

MAX_TURNS = 4
# Only these intent fields can influence a later turn. Never copy results,
# profile data, old retrieval scores, generated explanations or capabilities.
_INHERIT = (
    "themes",
    "excluded_themes",
    "search_terms",
    "platform",
    "chinese_required",
    "coop_required",
    "coop_mode",
    "players",
    "single_player_required",
    "exclude_horror",
    "budget_currency_conflict",
)


def request_snapshot(body: RunInput, parent: RunRecord | None) -> dict:
    # Preserve the pre-P2 idempotency hash for unmodified requests.
    payload = body.model_dump(
        exclude={"parent_run_id", "release_player_count", "rerank", "personalize"}
    )
    for option in ("rerank", "personalize", "release_player_count"):
        if getattr(body, option):
            payload[option] = True
    if parent is None:
        return payload
    if parent.status not in {"completed", "partial"}:
        raise HTTPException(409, "只可补充已完成或部分完成的推荐。")
    prior = parent.intent
    history = [*parent.request_payload.get("history", []), parent.query]
    if len(history) >= MAX_TURNS:
        raise HTTPException(409, "已达到四轮上限，请重新发起推荐。")
    if body.release_player_count and (prior.get("players") or 0) <= 1:
        raise HTTPException(422, "上轮没有可以解除的人数限制。")
    for key in ("country", "exclude_owned", "budget_minor"):
        value = prior.get(key, parent.request_payload.get(key))
        if key in body.model_fields_set and payload[key] != value:
            raise HTTPException(422, "补充条件沿用原地区、预算和已拥有设置。修改时请重新发起推荐。")
        payload[key] = value
    return {
        **payload,
        "parent_run_id": parent.id,
        "history": history,
        "previous": {k: prior[k] for k in _INHERIT if k in prior},
    }


def check_refinement(request: dict, parsed: dict) -> None:
    """Reject explicit incompatible edits before admitting a new job."""
    previous = request["previous"]
    text = request["query"].casefold()
    old_platform = previous.get("platform", "PC")
    old_players = previous.get("players")
    if parsed["platform"] != old_platform and (
        parsed["platform"] != "PC" or re.search(r"(?<![a-z0-9])pc(?![a-z0-9])|电脑", text)
    ):
        raise HTTPException(422, "切换游玩平台时请重新设置条件。")
    if old_players and parsed["players"] and parsed["players"] != old_players:
        raise HTTPException(422, "更改指定人数时请重新设置条件。")
    if (
        request.get("release_player_count")
        and parsed["players"]
        and not re.search(r"取消|不再|不限|解除|去掉|remove|drop", text)
    ):
        raise HTTPException(422, "取消人数限制时请勿同时指定新人数。")
    if previous.get("coop_required") and (
        "合作" in parsed["excluded_themes"]
        or (
            parsed["coop_mode"] != previous["coop_mode"]
            and (parsed["coop_mode"] == "local" or re.search(r"在线|线上|联机|online", text))
        )
    ):
        raise HTTPException(422, "更改合作方式时请重新设置条件。")
    if parsed["coop_required"] and "合作" in previous.get("excluded_themes", []):
        raise HTTPException(422, "上轮已排除合作，请重新设置条件。")
    if parsed["budget_minor"] is not None and request["budget_minor"] not in (
        None,
        parsed["budget_minor"],
    ):
        raise HTTPException(422, "更改预算时请重新设置条件。")


def retrieval_query(request: dict) -> str:
    return "\n".join([*request.get("history", []), request["query"]])


def merge_intent(request: dict, current: dict) -> dict:
    prior = request.get("previous")
    result = {**current, "turn": len(request.get("history", [])) + 1}
    if not prior:
        return result
    for field in (
        "chinese_required",
        "exclude_horror",
        "single_player_required",
        "coop_required",
        "budget_currency_conflict",
    ):
        result[field] = prior.get(field) or current[field]
    if result["chinese_required"]:
        result["chinese_optional"] = False
    if prior.get("coop_required"):
        result["coop_mode"] = prior["coop_mode"]
    result["platform"] = prior.get("platform", "PC")
    result["players"] = (
        None if request.get("release_player_count") else prior.get("players") or current["players"]
    )
    result["player_count_released"] = bool(request.get("release_player_count"))
    for field in ("excluded_themes", "themes", "search_terms"):
        result[field] = list(dict.fromkeys([*prior.get(field, []), *current[field]]))
    for field in ("themes", "search_terms"):
        result[field] = [s for s in result[field] if s not in result["excluded_themes"]]
    return result


def clarification(intent: dict, has_results: bool) -> dict | None:
    if intent.get("turn", 1) >= MAX_TURNS:
        return None
    if (intent.get("players") or 0) > 1 and not has_results:
        mode = "本地合作" if intent.get("coop_mode") == "local" else "在线合作"
        return {
            "question": (
                f"未找到符合全部条件且已核验 {intent['players']} 人{mode}的游戏。"
                "愿意保留其他条件，只取消人数限制吗？"
            ),
            "options": [],
        }
    if intent.get("single_player_required") and not has_results:
        return {
            "question": "未找到符合全部条件且已核验单人模式的游戏。若要修改这项要求，请重新设置条件。",
            "options": [],
        }
    if not has_results:
        return {
            "question": "保留已有要求，还可以补充哪些游戏名或玩法线索？",
            "options": ["探索解谜", "策略经营", "剧情冒险"],
        }
    choices = []
    if not intent.get("chinese_required"):
        choices.append("必须支持中文")
    if not intent.get("exclude_horror"):
        choices.append("不要恐怖")
    if not (
        intent.get("coop_required")
        or intent.get("single_player_required")
        or "合作" in intent.get("excluded_themes", [])
    ):
        choices.append("需要在线合作")
    return {
        "question": "还想加上哪些条件？" if choices else "还想尝试哪种玩法？",
        "options": choices,
    }
