"""Load the sample data into the configured database (``make seed``).

Creates missing tables, then loads the configured sample data only when the database is
empty, so running it twice is harmless. Prints one seeded ticket and the customer count as a
checkpoint - the newest ticket in the dataset, so the script works for any SAMPLE_DATA_DIR
(sample_data, sample_data_niletel, ...).
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.database import create_tables, dispose_engine, session_scope
from app.repositories import CustomerRepository, TicketRepository
from app.services.seed_service import bootstrap_demo_data


async def main() -> int:
    await create_tables()
    result = await bootstrap_demo_data()
    print("loaded sample data" if result.loaded else "database not empty; nothing loaded")
    for table, count in result.counts.items():
        print(f"  {table}: {count}")
    async with session_scope() as session:
        rows, _total = await TicketRepository(session).page(limit=1)
        customers = await CustomerRepository(session).count()
        if not rows:
            print("no tickets were seeded")
            return 1
        ticket = rows[0]
        owner = await CustomerRepository(session).get(ticket.customer_id)
        print(f"{ticket.number} {ticket.subject!r} for {owner.company if owner else '?'}; {customers} customers")
    await dispose_engine()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
