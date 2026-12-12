#!/usr/bin/env python3
"""Create a synthetic SQLite catalog in a new directory. Ignores DATABASE_URL."""

import argparse
from pathlib import Path

from playmatch.database import Database
from playmatch.models import SteamDirectoryApp


def prepare(directory: Path):
    directory.mkdir(parents=True, exist_ok=False)
    database = Database(f"sqlite:///{directory.resolve() / 'demo.db'}")
    try:
        database.migrate()
        with database.sessions() as session, session.begin():
            for appid, name in (
                (4100000001, "Synthetic Observatory"),
                (4100000002, "Synthetic Soundtrack"),
            ):
                session.add(
                    SteamDirectoryApp(
                        appid=appid,
                        name=name,
                        name_normalized=name.casefold(),
                        first_seen=1,
                        last_seen=1,
                        source_modified=1,
                    )
                )
    finally:
        database.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    try:
        prepare(parser.parse_args().directory)
    except FileExistsError:
        parser.error("Choose a new directory for the synthetic database")
