# Real embeddings

Knowledge search has two halves: the embeddings (how text becomes a vector) and the store (where
the vectors live). Both are swappable, and both default to the offline setup so the test suite
never needs a key.

| Setting | Default | What it does |
| --- | --- | --- |
| `EMBEDDING_PROVIDER` | `fake` | `fake` = hashed word vectors, offline. `openai` = any OpenAI-compatible `/embeddings` endpoint |
| `EMBEDDING_MODEL` | empty | The model id, e.g. `gemini-embedding-2` |
| `EMBEDDING_API_KEY` | empty | Falls back to `LLM_API_KEY` |
| `EMBEDDING_BASE_URL` | empty | Falls back to `OPENAI_BASE_URL` |
| `EMBEDDING_OUTPUT_DIMENSIONS` | `0` | `0` = the model's own size. Otherwise the size to request |
| `EMBEDDING_DIMENSIONS` | `384` | Fake embeddings only. A real model reports its own size |

`openai` here means the protocol, not the company. The chat model already talks to Google AI Studio
through the same kind of endpoint (`docs/REAL_LLM.md`), so one key and one base URL can serve both.

## Google AI Studio (free tier)

`.env`:

```dotenv
EMBEDDING_PROVIDER=openai
EMBEDDING_MODEL=gemini-embedding-2
EMBEDDING_API_KEY=<the same AI Studio key you use for the chat model>
EMBEDDING_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
EMBEDDING_OUTPUT_DIMENSIONS=0
```

Prove it before touching the app:

```bash
uv run python scripts/check_embeddings.py --call
```

It embeds three sentences and prints the vector size and two similarities. The Arabic and English
sentences say the same thing; the third is a different topic. If the first number is not clearly
higher than the second, the model is not handling Arabic and search will stay bad.

Notes that matter:

- `gemini-embedding-2` returns **3072** values by default and normalises them for you. Google
  recommends 768, 1536 or 3072 when you shrink the vectors; 768 is cheaper to store and scored
  about the same as 1536 on Google's own multilingual benchmark.
- `gemini-embedding-001` (the older model) needs **manual normalisation** when you ask for fewer
  than 3072 dimensions. This code does not normalise, so with that model leave
  `EMBEDDING_OUTPUT_DIMENSIONS=0` and accept 3072.
- `text-embedding-004` is retired; do not use it.
- Free-tier quotas change. If a call returns 429, wait or lower `chunk_size` traffic by reindexing
  once rather than on every request.
- One request may carry at most **100** inputs (Google's own error: "at most 100 requests can
  be in one batch"), and a knowledge base is far larger than that, so documents are embedded
  in batches of 64 and the vectors are joined in order. A single search still costs one request.
- Model ids on free tiers also change. If a call returns 404, list what your key can use and copy
  an id that contains `embedding`:

  ```bash
  uv run python scripts/check_llm.py --models
  ```

  or check <https://ai.google.dev/gemini-api/docs/embeddings> for the current id.

## The free tier: 100 requests a minute, and the disk cache

Google's free tier allows about 100 embedding requests a minute, and one batch is one request, so a
knowledge base bigger than that hits `429 RESOURCE_EXHAUSTED` partway through the index. The client
does not give up on that: it waits the time the provider asks for (`Please retry in 54.1s`), capped
at `MAX_RETRY_WAIT_SECONDS` (120 s), and sends the same batch again, up to `MAX_ATTEMPTS` (4). The
log line says `waiting 54s for the free-tier limit before retrying a batch of 48`.

Vectors are also kept on disk (`EMBEDDING_CACHE_PATH`, default `data/embedding_cache.jsonl`), keyed
by model, requested size and the text itself. The in-memory store starts empty on every boot, so
without the cache each restart re-embeds the whole knowledge base and spends the quota again; with
it, the first boot pays once and later boots read the file. The file is append-only JSON lines, one
per text, and deleting it is safe: the next boot simply embeds everything again.

## Other endpoints

OpenAI itself: `EMBEDDING_MODEL=text-embedding-3-small` (1536 values, `EMBEDDING_OUTPUT_DIMENSIONS`
can shrink it), no base URL.

A local Ollama server: `EMBEDDING_BASE_URL=http://localhost:11434/v1`,
`EMBEDDING_MODEL=nomic-embed-text`, and any non-empty `EMBEDDING_API_KEY` (the client refuses to
start without one).

## What you must reindex

The vector store creates its collection with the size the model returns, and refuses to search a
collection built by a different model:

```
Qdrant collection 'clouddesk_knowledge' holds 384-dimensional vectors but the embedding model now
returns 3072. Delete the collection (or set a new QDRANT_COLLECTION name), then reindex.
```

So after changing `EMBEDDING_PROVIDER`, `EMBEDDING_MODEL` or `EMBEDDING_OUTPUT_DIMENSIONS`:

1. `VECTOR_STORE=memory` (the default): just restart the server. The index lives in the process and
   is rebuilt on the first search.
2. `VECTOR_STORE=qdrant`: reindex explicitly, as an admin:

   ```bash
   TOKEN=$(curl -s -X POST localhost:8000/api/v1/auth/demo-login \
     -H 'content-type: application/json' -d '{"role":"admin"}' | python -c 'import json,sys;print(json.load(sys.stdin)["access_token"])')
   curl -s -X POST localhost:8000/api/v1/knowledge/reindex -H "authorization: Bearer $TOKEN"
   ```

   If the collection size does not match, the reindex is what recreates it: `reindex` empties the
   collection first. If Qdrant still complains, delete the collection in the Qdrant dashboard (or
   point `QDRANT_COLLECTION` at a new name) and reindex again.

Old vectors and new vectors must never be mixed: a 3072-value query against 384-value points
returns nothing useful, which looks exactly like "search is broken" with no error.

## Arabic

The fake embeddings match shared words, so Arabic questions already find Arabic articles after the
Arabic support patch. They cannot match a synonym or a paraphrase, and they cannot link an Arabic
question to an English article.

A multilingual model such as `gemini-embedding-2` handles both. The Arabic articles carry a
`## بالعربي` section, so either language retrieves the same article. Test it with
`scripts/check_embeddings.py --call`, then with a real ticket.
