"""Versioned offline seed for the application. Frozen benchmark inputs stay separate."""

import hashlib
import json
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from playmatch.catalog_seed import DATA, load_catalog, load_release
from playmatch.models import GameRecord
from playmatch.schemas import Game

SNAPSHOT = (
    "https://huggingface.co/datasets/FronkonGames/steam-games-dataset/blob/"
    "3465405ac8e9d9761f886a9163c16d84973791f9/games.csv"
)
PUBLISHED = "2026-12-20T06:16:18Z"
MODES = {"single": "单人", "online": "在线合作", "local": "本地合作"}


class Facts(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    app_id: int = Field(gt=0)
    name: str = Field(min_length=1, max_length=300)
    release_date: str
    developers: str = Field(min_length=1)
    publishers: str = Field(min_length=1)
    chinese: bool
    modes: list[Literal["single", "online", "local"]]
    genres: list[str]
    topics: list[str]


class Party(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    steam_app_id: int
    mode: Literal["online", "local"]
    sizes: list[int]
    url: str
    observed_at: str
    label: str = Field(min_length=1)

    def evidence(self, field):
        return {
            "field": field,
            "url": self.url,
            "label": self.label,
            "observed_at": self.observed_at,
        }


def snapshot(field, label):
    return {"field": field, "label": label, "url": SNAPSHOT, "observed_at": PUBLISHED}


def new_game(facts: Facts, aliases: list[str]) -> dict:
    app = facts.app_id
    store = f"https://store.steampowered.com/app/{app}/"
    tags = [t for t in facts.topics if t not in facts.genres]
    description = f"{facts.developers} 开发的{'、'.join(facts.genres)}游戏。"
    if tags:
        description += "社区标签包括" + "、".join(tags) + "。"
    return {
        "id": f"steam-{app}",
        "steam_app_id": app,
        "title": facts.name,
        "title_zh": aliases[0] if aliases else facts.name,
        "aliases": aliases,
        "description": description,
        "themes": facts.topics,
        "genres": facts.genres,
        "platforms": ["PC"],
        "chinese_support": "unknown",
        "coop": "unknown",
        "horror": "unknown",
        "image_url": f"https://cdn.akamai.steamstatic.com/steam/apps/{app}/header.jpg",
        "store_url": store,
        "metadata_status": "curated",
        "evidence": [
            {"field": "steam_app_id", "label": "按快照中的 AppID 打开 Steam 商店", "url": store},
            snapshot("description", "简介按快照中的开发商、类型与社区标签整理"),
        ],
    }


def enrich(row: dict, facts: Facts, parties: dict[str, Party]) -> dict:
    evidence = row["evidence"]
    evidence.append(snapshot("catalog_snapshot", "FronkonGames 历史快照，日期为数据集发布时间"))
    if facts.chinese and row["chinese_support"] == "unknown":
        row["chinese_support"] = "verified"
        evidence.append(snapshot("chinese_support", "快照语言表列有简体中文，未核验字幕和配音"))
    modes = list(dict.fromkeys([*facts.modes, *parties]))
    for mode in modes:
        field = "single_player" if mode == "single" else "coop_" + mode
        if mode in facts.modes:
            evidence.append(snapshot(field, f"快照商店功能列有{MODES[mode]}"))
        else:
            evidence.append(parties[mode].evidence(field))
    for mode, party in parties.items():
        evidence.append(party.evidence("players_" + mode))
    if row["coop"] == "unknown":
        row["coop"] = next((m for m in ("online", "local") if m in modes), "unknown")
    # Keep the upstream credit strings intact. Commas can belong to a studio name.
    row["details"] = {
        "developers": [facts.developers],
        "publishers": [facts.publishers],
        "release_date": facts.release_date,
        "play_modes": modes,
        "party_sizes": {m: p.sizes for m, p in parties.items()},
    }
    return Game.model_validate(row).model_dump()


def load_runtime_catalog(directory: Path = DATA) -> list[dict]:
    manifest = json.loads((directory / "catalog-p5-release.json").read_bytes())
    if manifest.get("schema_version") != 1 or manifest.get("total_games") != 500:
        raise ValueError("Invalid P5 release")

    def read(name, kind):
        part = manifest["files"][name]
        raw = (directory / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != part["sha256"]:
            raise ValueError("P5 checksum mismatch")
        rows = json.loads(raw)
        if not isinstance(rows, kind) or len(rows) != part["count"]:
            raise ValueError("P5 part count mismatch")
        return rows

    facts = [Facts.model_validate(f) for f in read("catalog-p5.json", list)]
    ids = {f.app_id for f in facts}
    base = {g["steam_app_id"]: g for g in load_release(directory)}
    if len(ids) != 500 or len(facts) != 500 or not ids.issuperset(base):
        raise ValueError("Invalid P5 identities")
    aliases = read("aliases-p5.json", dict)
    if not aliases.keys() <= {str(i) for i in ids - base.keys()}:
        raise ValueError("Unexpected P5 alias target")
    parties: dict[int, dict[str, Party]] = {}
    for raw in read("party-sizes-v1.json", list):
        party = Party.model_validate(raw)
        modes = parties.setdefault(party.steam_app_id, {})
        if party.steam_app_id not in ids or party.mode in modes:
            raise ValueError("Invalid or repeated party evidence")
        modes[party.mode] = party
    return [
        enrich(
            base.get(f.app_id) or new_game(f, aliases.get(str(f.app_id), [])),
            f,
            parties.get(f.app_id, {}),
        )
        for f in facts
    ]


def seed_catalog(session, catalog: list[dict] | None):
    """Upgrade unmodified historical seeds in place. Preserve catalog ownership."""
    explicit = catalog is not None or bool(os.getenv("PLAYMATCH_CATALOG_PATH"))
    if catalog is None:
        catalog = load_catalog() if explicit else load_runtime_catalog()
    legacy = (
        {} if explicit else {r["id"]: Game.model_validate(r).model_dump() for r in load_release()}
    )
    games = [Game.model_validate(raw) for raw in catalog]
    ids = [game.id for game in games]
    stored = {r.id: r for r in session.scalars(select(GameRecord).where(GameRecord.id.in_(ids)))}
    for game in games:
        existing = stored.get(game.id)
        payload = game.model_dump()
        if existing is None:
            session.add(GameRecord(id=game.id, title=game.title, payload=payload))
            continue
        if not explicit and (
            existing.metadata_origin != "manual"
            or existing.metadata_valid_until is not None
            or existing.recommendation_blocked
            or existing.title != game.title
            or existing.payload != legacy.get(game.id)
        ):
            continue
        existing.title = game.title
        existing.payload = payload
        existing.metadata_origin = "manual"
        existing.metadata_valid_until = None
        existing.recommendation_blocked = False
