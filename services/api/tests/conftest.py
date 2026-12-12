import os
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from playmatch.config import Settings
from playmatch.database import Database
from playmatch.main import create_app
from sqlalchemy import text
from sqlalchemy.engine import make_url


def game(
    identifier: str, title: str, themes: list[str], *, chinese="verified", coop="none", horror="no"
) -> dict:
    return {
        "id": identifier,
        "steam_app_id": 100 + len(identifier),
        "title": title,
        "title_zh": title,
        "description": "测试专用目录 " + " ".join(themes),
        "themes": themes,
        "genres": ["测试"],
        "platforms": ["PC"],
        "chinese_support": chinese,
        "coop": coop,
        "horror": horror,
        "image_url": "https://example.invalid/test.png",
        "store_url": "https://example.invalid/game",
        "evidence": [
            {
                "label": "synthetic test evidence, not production metadata",
                "url": "https://example.invalid/source",
                "field": "description",
                "observed_at": "2026-10-20T00:00:00Z",
            }
        ],
        "metadata_status": "curated",
        "estimated_hours": None,
    }


@pytest.fixture(autouse=True)
def offline_cn_prices(monkeypatch):
    """Opt in to CN lookups only in tests that install a fixture provider."""
    monkeypatch.setenv("STEAM_CN_PRICES_ENABLED", "false")


@pytest.fixture
def catalog():
    return [
        game("farm", "Farm", ["经营", "田园", "放松"], coop="online"),
        game("space", "Space", ["科幻", "太空", "探索"]),
        game("mystery", "Mystery", ["悬疑", "解谜", "剧情"], chinese="unknown", horror="unknown"),
        game("action", "Action", ["动作", "挑战"], coop="online", horror="yes"),
    ]


@pytest.fixture
def settings(tmp_path: Path):
    return Settings(
        database_url="sqlite:///" + str(tmp_path / "test.sqlite"),
        llm_api_key="",
        llm_model="",
        allowed_origins="http://localhost:3000",
    )


@pytest.fixture
def client(settings, catalog):
    with TestClient(create_app(settings, catalog=catalog)) as client:
        yield client


@pytest.fixture
def review_database_url(tmp_path):
    """Give each metadata review or worker test an isolated schema or SQLite file."""
    url = os.getenv("METADATA_REVIEW_TEST_DATABASE_URL")
    if not url:
        yield f"sqlite:///{tmp_path / 'review.sqlite'}"
        return
    if os.getenv("PLAYMATCH_ALLOW_DISPOSABLE_DB") != "yes":
        raise RuntimeError("Explicit disposable database permission required")
    parsed = make_url(url)
    if parsed.get_backend_name() != "postgresql":
        raise RuntimeError("Expected a PostgreSQL test URL")
    schema = "pm_review_" + uuid4().hex
    with closing(Database(url)) as admin:
        with admin.engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            yield parsed.update_query_dict({"options": "-csearch_path=" + schema})
        finally:
            with admin.engine.begin() as connection:
                connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))


@pytest.fixture
def review_db(review_database_url):
    with closing(Database(review_database_url)) as db:
        db.migrate()
        yield db
