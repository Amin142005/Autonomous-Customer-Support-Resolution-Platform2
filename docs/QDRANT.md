# Qdrant on Windows, without Docker

Qdrant stores the vectors; the app talks to it over HTTP on port 6333. The default
`VECTOR_STORE=memory` keeps everything in the API process, so nothing survives a restart and two
workers do not share an index. Qdrant fixes both.

These steps are for Windows 10/11 with git bash, the same shell the rest of the setup uses. No
Docker, no WSL, no admin rights: the Qdrant release is a single `.exe`.

## 1. Download and start the server

1. Open <https://github.com/qdrant/qdrant/releases/latest> and download
   **`qdrant-x86_64-pc-windows-msvc.zip`** (about 32 MB).
2. Create the folder `F:\qdrant` and extract the zip into it, so you have `F:\qdrant\qdrant.exe`.
3. Start it and leave the window open:

   ```bash
   cd /f/qdrant
   ./qdrant.exe
   ```

   The first run asks Windows Firewall for permission. Allow it on private networks; the app only
   needs `localhost`, so denying public networks is fine.

Qdrant writes its data to `F:\qdrant\storage` by default. Deleting that folder throws away every
vector; the knowledge base can always be reindexed from the database.

## 2. Check that it is running

In a second git bash window:

```bash
curl -s http://localhost:6333/healthz          # -> healthz check passed
curl -s http://localhost:6333/ | head -c 120   # -> {"title":"qdrant - vector search engine",...}
```

The web dashboard is at <http://localhost:6333/dashboard>. It lists collections, points and lets
you run a query by hand, which is useful when a demo goes wrong.

## 3. Point CloudDesk at it

In `F:\CloudDesk`:

```bash
uv add qdrant-client
```

`.env`:

```dotenv
VECTOR_STORE=qdrant
QDRANT_URL=http://localhost:6333
QDRANT_API_KEY=
QDRANT_COLLECTION=clouddesk_knowledge
```

`QDRANT_API_KEY` stays empty: a local Qdrant has no authentication. Then restart the API
(`uv run uvicorn app.main:app --reload --app-dir backend`).

On the first search the app finds the collection empty and indexes the knowledge articles from the
database by itself. To do it explicitly, as an admin:

```bash
TOKEN=$(curl -s -X POST localhost:8000/api/v1/auth/demo-login \
  -H 'content-type: application/json' -d '{"role":"admin"}' \
  | python -c 'import json,sys;print(json.load(sys.stdin)["access_token"])')
curl -s -X POST localhost:8000/api/v1/knowledge/reindex -H "authorization: Bearer $TOKEN"
```

`reindex` empties the collection and rebuilds it, which is also what you need after changing the
embedding model (`docs/EMBEDDINGS.md`).

## 4. Prove retrieval works against the real server

```bash
uv run python scripts/check_qdrant.py
```

It prints the URL, whether the server answered, its version, the collection's vector size and how
many chunks are stored. Then run a real hybrid search, the same path a ticket takes:

```bash
uv run python scripts/check_qdrant.py --search "كيف أغير كلمة سر الواي فاي"
uv run python scripts/check_qdrant.py --search "my internet keeps disconnecting"
```

Each hit prints its score, title and `kb://` source. No results, or unrelated titles, means the
index is empty or was built with another embedding model. `--ingest` indexes
`SAMPLE_DATA_DIR/knowledge_base/*.md` straight into the store, without the database, which is the
quickest way to see the whole pipeline work:

```bash
SAMPLE_DATA_DIR=sample_data_niletel uv run python scripts/check_qdrant.py --ingest --search "استرداد"
```

## What was verified, and what was not

The adapter was run against a real Qdrant **1.20.3** server (Linux build) with this repository:

- `health`, `count`, `add_documents`, `search`, `list_chunks`, `delete(article_ids)`, `delete(None)`
  and the category filter all worked: 15 of 15 checks passed, 46 chunks from the CloudDesk articles
  and 112 chunks from the NileTel articles.
- The collection was created with the size the embedding model reported, and pointing a
  differently sized model at the same collection raised the mismatch error instead of mixing
  vectors.
- `scripts/check_qdrant.py` itself ran against that server, including the hybrid search path.

Not verified: Qdrant on Windows specifically (the Linux binary of the same version was used), the
Qdrant Cloud hosted service, and `QDRANT_API_KEY` authentication. Nothing in the adapter is
platform-specific, but the first Windows run is still the first one.

## When something goes wrong

| Symptom | Cause | Fix |
| --- | --- | --- |
| `reachable : NO` | server not started, or another program holds port 6333 | start `qdrant.exe`, or check `netstat -ano \| findstr 6333` |
| `ModuleNotFoundError: qdrant_client` | package not installed in this environment | `uv add qdrant-client`, then `uv sync` |
| `holds 384-dimensional vectors but the embedding model now returns 3072` | collection built by another model | delete the collection in the dashboard (or set a new `QDRANT_COLLECTION`), then reindex |
| search returns nothing | collection empty | `python scripts/check_qdrant.py --ingest` or the admin reindex above |
| `Connection refused` after a reboot | Qdrant is not a Windows service | start `qdrant.exe` again before the demo |
