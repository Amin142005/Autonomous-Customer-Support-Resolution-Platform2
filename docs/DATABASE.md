# Postgres on Windows, without Docker

The app talks to its database through SQLAlchemy, so the same code runs on SQLite and Postgres.
SQLite (`DATABASE_URL=sqlite+aiosqlite:///./data/support.db`) is the demo default: one file, no
server, nothing to install. Postgres is what a real deployment uses, and it runs natively on
Windows as a normal service.

`asyncpg` is a normal dependency now (`uv sync` installs it), and a plain `postgresql://` URL is
rewritten to the async driver for you, so the string you paste into `psql` also works in `.env`.

## 1. Install Postgres

Download the Windows installer from <https://www.postgresql.org/download/windows/> (the EDB
installer). During setup:

- keep port **5432**;
- write down the superuser password you choose;
- leave the "Stack Builder" checkbox off, it is not needed.

The server then runs as a Windows service and starts with the machine. Nothing else to start by
hand. `psql` lives in `C:\Program Files\PostgreSQL\<version>\bin`; if `psql` is not found in git
bash, add that folder to `PATH` or call it with the full path.

## 2. Create the database

Open "SQL Shell (psql)" from the Start menu (or `psql -U postgres` in git bash) and run:

```sql
CREATE USER clouddesk WITH PASSWORD 'choose-a-strong-password';
CREATE DATABASE clouddesk OWNER clouddesk;
\q
```

If you would rather use the `postgres` superuser for a local demo, skip the user and only create
the database. A dedicated user is what you would do for anything shared.

## 3. Point CloudDesk at it

`.env`:

```dotenv
DATABASE_URL=postgresql+asyncpg://clouddesk:choose-a-strong-password@localhost:5432/clouddesk
```

`postgresql://clouddesk:...@localhost:5432/clouddesk` works too; the app adds `+asyncpg` itself.
`postgres://` (the Heroku/Supabase spelling) is accepted as well.

Then:

```bash
uv sync
uv run python scripts/check_db.py --counts
```

Expected:

```
url    : postgresql+asyncpg://clouddesk:***@localhost:5432/clouddesk
driver : asyncpg
probe  : ok - connected
server : PostgreSQL 17.x ...
  tickets            13
  customers          8
  support_articles   15
```

If the tables are missing, start the app once: in `DEMO_MODE=true` it creates them and loads the
demo data on boot, exactly as it does on SQLite.

## 4. Health check

`/health/ready` now really probes the database. With Postgres:

```bash
curl -s localhost:8000/health/ready
```

```json
{"status":"ready","checks":{"database":{"status":"ok","detail":"connected"}, ...}}
```

A wrong password, a stopped service or a missing database returns `503` with
`"database": {"status": "error", "detail": "database connection failed: InvalidPasswordError"}`.
The detail carries the exception class only, never the URL, host, user or password. The probe has
a two second timeout so a hung server cannot hang the health endpoint.

## 5. The schema, and what `create_all` does not do

The app creates missing tables from the SQLAlchemy models. That is enough for the demo and it is
what the boot path does. `database/schema.sql` stays the authority for a real deployment because
it also adds:

- the `set_updated_at()` trigger on every table;
- the row level security policies in `database/rls_policies.sql` (Supabase style);
- the incremental migrations under `database/migrations/`.

For a Supabase-style deployment, apply `schema.sql`, then `rls_policies.sql`, then
`database/seed.sql` (regenerated with `python scripts/generate_seed_sql.py`). The demo data in that
file is the same 13 tickets, 8 customers and 15 articles the SQLite bootstrap loads;
`tests/unit/test_seed.py` fails if the file is out of date.

## 6. What happens to the old SQLite file

Nothing is deleted and nothing is migrated automatically:

- `data/support.db` stays on disk and the app simply stops reading it once `DATABASE_URL` points at
  Postgres. Keep it as a backup, or delete it.
- In `DEMO_MODE=true` the demo data is loaded into the new database on the first boot, so the demo
  looks the same. Anything you created by hand in SQLite (tickets you opened during testing) does
  not move over.
- `CHECKPOINT_DB_PATH` (`./data/checkpoints.db`) is separate: the agent's LangGraph checkpointer is
  a SQLite file even when the main database is Postgres. Leave it as it is.
- Going back is just as easy: restore the old `DATABASE_URL` line and restart.

## 7. When something goes wrong

| Symptom | Cause | Fix |
| --- | --- | --- |
| `database connection failed: InvalidPasswordError` | wrong password or user in the URL | recreate the user, or fix `DATABASE_URL` (special characters in a password must be URL-encoded) |
| `database connection failed: InvalidCatalogNameError` | the database does not exist | `CREATE DATABASE clouddesk OWNER clouddesk;` |
| `database connection failed: ConnectionRefusedError` | the service is not running, or another port | check `services.msc` for `postgresql-x64-<version>`, or `netstat -ano \| findstr 5432` |
| `database did not answer within 2s` | server up but overloaded or firewalled | check the Postgres log under `C:\Program Files\PostgreSQL\<version>\data\log` |
| `psql` not found | not on `PATH` | use the full path, or add `...\PostgreSQL\<version>\bin` |
| tables missing | app never started against this database | start the app once, or apply `database/schema.sql` |
| `ModuleNotFoundError: asyncpg` | environment out of date | `uv sync` |

## What was verified, and what was not

Verified against a real PostgreSQL server (16.2, started on TCP 127.0.0.1:55432), with no SQLite
in the path:

- `asyncpg` connects through the app's own engine, and the app created all 16 tables from the models
  on first boot.
- The demo data loaded into Postgres: 120 tickets, 100 customers, 28 articles, 3 profiles with
  `SAMPLE_DATA_DIR=sample_data_niletel` (13 / 8 / 15 with the default `sample_data`).
- `/health/ready` returned 200 with `"database": {"status": "ok", "detail": "connected"}`.
- Demo login returned a token; `GET /api/v1/tickets` returned 20 rows; an Arabic
  `POST /api/v1/knowledge/search` returned the right article first
  (`تغيير كلمة سر الواي فاي`, 0.040); creating a ticket returned 201 and reading it back returned 200.
- `scripts/check_db.py --counts` printed the same row counts, and reported the missing tables
  before the app had ever started.
- The full suite still runs on SQLite: 512 passed, 1 skipped. With
  `CLOUDDESK_TEST_POSTGRES_URL` set, the integration test runs against the real server too.

Not verified: the Windows installer and the Windows service specifically, PostgreSQL 17, applying
`database/schema.sql` + RLS to a live server, and Supabase itself. The app path is driver-level and
platform independent, but the first Windows run is the first one.
