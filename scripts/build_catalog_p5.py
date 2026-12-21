"""Rebuild the compact P5 facts from a pinned, local Steam Games Dataset CSV.

No network, no database access, no third-party descriptions or prices. The
runtime never loads the CSV. See docs/catalog-p5.md for attribution and limits.
"""

import argparse
import ast
import csv
import hashlib
import json
import re
import unicodedata
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

DATA = Path(__file__).resolve().parents[1] / "data"
CSV_SHA256 = "7ad4cf951d25c6799cd1fc7f76a46ffbdd02e9c8cef71bfe4574ac981787ab40"
GENRES = {
    "Action": "动作",
    "Adventure": "冒险",
    "Indie": "独立",
    "RPG": "角色扮演",
    "Simulation": "模拟",
    "Strategy": "策略",
    "Casual": "休闲",
    "Racing": "竞速",
    "Sports": "体育",
    "Massively Multiplayer": "大型多人在线",
}
# Tags are editorial search hints. Only the Categories column supplies mode evidence.
TOPICS = {
    "Open World": "开放世界",
    "Action": "动作",
    "Adventure": "探索",
    "FPS": "第一人称射击",
    "Story Rich": "剧情",
    "Shooter": "射击",
    "RPG": "角色扮演",
    "Survival": "生存",
    "First-Person": "第一人称",
    "Strategy": "策略",
    "Simulation": "模拟",
    "Horror": "恐怖",
    "Sandbox": "沙盒",
    "Atmospheric": "氛围",
    "Pixel Graphics": "像素",
    "Anime": "动漫",
    "Building": "建造",
    "Funny": "幽默",
    "Psychological Horror": "心理恐怖",
    "Open World Survival Craft": "开放世界生存",
    "Survival Horror": "生存恐怖",
    "Base-Building": "基地建设",
    "Crafting": "制作",
    "Management": "经营",
    "Zombies": "丧尸",
    "Exploration": "探索",
    "Third Person": "第三人称",
    "Action RPG": "动作角色扮演",
    "War": "战争",
    "Hack and Slash": "砍杀",
    "Souls-like": "类魂",
    "Difficult": "挑战",
    "Puzzle": "解谜",
    "Physics": "物理",
    "Military": "军事",
    "Post-apocalyptic": "末世",
    "Historical": "历史",
    "Choices Matter": "选择影响剧情",
    "Fantasy": "奇幻",
    "Third-Person Shooter": "第三人称射击",
    "Stealth": "潜行",
    "Sci-fi": "科幻",
    "Platformer": "平台跳跃",
    "Rogue-like": "类 Rogue",
    "Roguelike": "类 Rogue",
    "Automobile Sim": "车辆模拟",
    "Driving": "驾驶",
    "Medieval": "中世纪",
    "Cute": "可爱",
    "Turn-Based Combat": "回合制战斗",
    "Visual Novel": "视觉小说",
    "Tactical": "战术",
    "Fighting": "格斗",
    "Action Roguelike": "动作肉鸽",
    "Action-Adventure": "动作冒险",
    "Space": "太空",
    "Character Customization": "角色定制",
    "Relaxing": "放松",
    "Multiple Endings": "多结局",
    "RTS": "即时战略",
    "JRPG": "日式角色扮演",
    "Rogue-lite": "轻度肉鸽",
    "Roguelite": "轻度肉鸽",
    "Racing": "竞速",
    "Economy": "经济",
    "Mystery": "悬疑",
    "Detective": "推理",
    "Farm Sim": "田园",
    "Farming Sim": "田园",
    "Cozy": "温馨",
    "City Builder": "城市建设",
    "Colony Sim": "殖民模拟",
    "Tower Defense": "塔防",
    "Automation": "自动化",
    "Survival Craft": "生存制作",
    "Grand Strategy": "大战略",
    "Turn-Based Strategy": "回合制策略",
    "Deckbuilding": "卡组构筑",
    "Card Game": "卡牌",
    "Life Sim": "生活模拟",
    "MOBA": "多人竞技",
    "Competitive": "竞技",
    "Metroidvania": "类银河战士恶魔城",
    "Dungeon Crawler": "地牢探索",
    "Interactive Fiction": "互动小说",
    "Rhythm": "节奏",
    "Music": "音乐",
    "Puzzle Platformer": "平台解谜",
    "Comedy": "喜剧",
    "Romance": "爱情",
    "Battle Royale": "大逃杀",
    "Space Sim": "太空模拟",
    "Cyberpunk": "赛博朋克",
    "Futuristic": "科幻",
    "World War II": "二战",
    "Magic": "魔法",
    "Dragons": "龙",
    "Strategy RPG": "策略角色扮演",
    "Fishing": "钓鱼",
    "Cooking": "烹饪",
    "Nature": "自然",
    "Parkour": "跑酷",
    "Martial Arts": "武术",
    "Roguelike Deckbuilder": "肉鸽卡组构筑",
    "Board Game": "桌游",
    "Time Management": "时间管理",
}
MODES = {"Single-player": "single", "Online Co-op": "online", "Shared/Split Screen Co-op": "local"}
EXCLUDE = re.compile(
    r"\b(playtest|demo|soundtrack|prologue|dedicated server|dlc|benchmark|test server|hentai|nsfw)\b",
    re.I,
)


def norm(title):
    return "".join(c for c in unicodedata.normalize("NFC", title).casefold() if c.isalnum())


def tokens(text):
    return [word.strip() for word in text.split(",") if word.strip()]


def steam_identity(row):
    asset = urlsplit(row["Header image"])
    return (
        asset.scheme == "https"
        and asset.hostname is not None
        and asset.hostname.endswith(".steamstatic.com")
        and f"/steam/apps/{row['AppID']}/" in asset.path
    )


def facts(row, original):
    if row["Windows"] != "True" or not steam_identity(row):
        return None
    name = " ".join(row["Name"].split())
    genres = [GENRES[g] for g in tokens(row["Genres"]) if g in GENRES]
    tags = tokens(row["Tags"])
    chinese = "Simplified Chinese" in ast.literal_eval(row["Supported languages"])
    if original is not None:
        if norm(name) != norm(original):
            raise ValueError(f"Title mismatch for {row['AppID']}")
    elif (
        # Crosshair X and Wallpaper Engine also carry game genres. Exclude
        # both utilities and the retired Age of Empires II edition.
        int(row["AppID"]) in {1366800, 431960, 221380}
        or "Utilities" in tokens(row["Genres"])
        or not chinese
        or not genres
        or not tags
        or not row["Categories"]
        or not row["Developers"]
        or not row["Publishers"]
        or EXCLUDE.search(name)
        or not name
        or not name.isprintable()
        or set(tags[:5]).intersection({"Sexual Content", "Nudity", "Hentai", "NSFW", "Adult Only"})
        or "VR Only" in tokens(row["Categories"])
    ):
        return None
    release = datetime.strptime(row["Release date"], "%b %d, %Y").date().isoformat()
    if release > "2026-12-20":
        return None
    modes = [mode for flag, mode in MODES.items() if flag in tokens(row["Categories"])]
    topics = list(dict.fromkeys(TOPICS[t] for t in tags[:12] if t in TOPICS))[:5]
    return {
        "app_id": int(row["AppID"]),
        "name": name,
        "release_date": release,
        "developers": " ".join(row["Developers"].split()),
        "publishers": " ".join(row["Publishers"].split()),
        "chinese": chinese,
        "modes": modes,
        "genres": genres,
        "topics": topics,
    }


def build(path):
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != CSV_SHA256:
            raise ValueError("Unexpected upstream CSV. Review a new release separately.")
    base = {
        row["steam_app_id"]: row["title"]
        for filename in ("catalog.json", "catalog-v06.json")
        for row in json.loads((DATA / filename).read_text(encoding="utf-8"))
    }
    candidates = []
    existing = {}
    csv.field_size_limit(2_000_000)
    with path.open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            app = int(row["AppID"])
            if app in base:
                existing[app] = facts(row, base[app])
                continue
            positive = int(row["Positive"] or 0)
            if positive <= 1000 or 5 * int(row["Negative"] or 0) >= 2 * positive:
                continue
            try:
                entry = facts(row, None)
            except (ValueError, SyntaxError):
                continue
            if entry:
                candidates.append((-positive, app, entry))
    if set(existing) != set(base) or not all(existing.values()):
        raise ValueError(f"Missing base facts: {[a for a in base if not existing.get(a)]}")
    seen = {norm(name) for name in base.values()}
    for _, app, entry in sorted(candidates):
        name = norm(entry["name"])
        if not name or name in seen or app in existing:
            continue
        existing[app] = entry
        seen.add(name)
        if len(existing) == 500:
            break
    if len(existing) != 500:
        raise ValueError("Insufficient distinct identities")
    return list(existing.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    rows = build(args.source)
    entries = [json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in rows]
    args.output.write_text("[\n" + ",\n".join(entries) + "\n]\n", encoding="utf-8")
    print(f"{len(entries)} records written")


if __name__ == "__main__":
    main()
