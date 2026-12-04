"""Say what database the app is configured to use, and prove it answers.

    python scripts/check_db.py

Prints the driver and the URL with the password hidden, asks the server for its version, counts
the rows the demo cares about, and shows what ``/health/ready`` reports. Exit code 0 when the
database answered and its tables exist, 1 otherwise.

SQLite needs nothing started. For Postgres, see docs/DATABASE.md.
"""

import argparse
import asyncio
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "backend"))

from app.core.config import get_settings
from app.core.database import get_engine, normalize_database_url
from app.core.readiness import readiness
from sqlalchemy import text
from sqlalchemy.engine import make_url

TABLES = ("tickets", "customers", "support_articles", "profiles", "workflow_runs")


async def _report(show_counts: bool) -> int:
    settings = get_settings()
    url = normalize_database_url(settings.database_url)
    parsed = make_url(url)
    print(f"url    : {parsed.render_as_string(hide_password=True)}")
    print(f"driver : {parsed.get_driver_name() or '(default)'}")

    ready = await readiness(settings)
    database = ready.checks.database
    print(f"probe  : {database.status}{' - ' + database.detail if database.detail else ''}")
    if database.status != "ok":
        print("\nThe database did not answer. For Postgres: is the service running, and does the")
        print("database exist? docs/DATABASE.md has the create-user and create-database commands.")
        return 1

    engine = get_engine(url)
    try:
        async with engine.connect() as connection:
            version = (await connection.execute(text("select version()"))).scalar_one()
            print(f"server : {str(version).split(',')[0]}")
            if not show_counts:
                return 0
            missing = []
            for table in TABLES:
                try:
                    count = (
                        await connection.execute(text(f"select count(*) from {table}"))
                    ).scalar_one()
                except Exception:  # noqa: BLE001 - a missing table is the answer here
                    missing.append(table)
                    continue
                print(f"  {table:<18} {count}")
    except Exception as exc:  # noqa: BLE001 - connection problems are the answer here
        print(f"connection failed: {type(exc).__name__}")
        return 1
    if missing:
        print(f"\nmissing tables: {', '.join(missing)}")
        print(
            "Start the app once (it creates them), or apply database/schema.sql, then run this again."
        )
        return 1
    print("\nOK: the database answers and the app's tables are there.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--counts", action="store_true", help="also count rows in the main tables")
    args = parser.parse_args()
    return asyncio.run(_report(args.counts))


if __name__ == "__main__":
    raise SystemExit(main())
