# Switching CloudDesk to a real model

The app ships with `LLM_PROVIDER=fake`: every workflow runs deterministically offline and the
"AI" replies are templates. Nothing else changes when you switch to a real model - the same
workflow, the same approval gates, the same audit trail.

## Check the current state

```bash
python scripts/check_llm.py          # what is set, what is missing, the recipes
python scripts/check_llm.py --call   # one tiny real call: proves the key and model work
```

The same report is at `GET /api/v1/dev/llm-check` while `DEMO_MODE=true`.

## Pick a provider

Put the block in `.env`, then restart the backend. Every option below speaks the OpenAI
protocol, so one client package (`openai`) covers all three, and switching provider is three
lines. The ids were current in December 2026; free tiers and model ids drift, so if a call says
"model not found", copy the current id from the provider's own model list.

| | Google AI Studio | Groq | OpenRouter |
|---|---|---|---|
| `LLM_PROVIDER` | `openai` | `openai` | `openai` |
| `OPENAI_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta/openai/` | `https://api.groq.com/openai/v1` | `https://openrouter.ai/api/v1` |
| `LLM_MODEL` | `gemini-4-hydrogen` | `openai/gpt-oss-20b` | `google/gemma-4-31b-it:free` |
| `LLM_API_KEY` | `AIza...` | `gsk_...` | `sk-or-...` |
| package | `uv sync --extra openai` | `uv sync --extra openai` | `uv sync --extra openai` |

If a call fails with "model not found", the id moved. List what your key can use and copy one:

```bash
uv run python scripts/check_llm.py --models
```

Free tiers are rate limited (Groq counts requests per minute and per day per model; OpenRouter's
`:free` models allow 20 requests a minute and 50 a day without credits). One workflow run makes
six model calls, so a single demo run is cheap, and a burst of runs can return 429.

`--call` asks for the same **structured** output the agents ask for, not a chat reply. That
distinction matters: a provider can answer plain text and still reject the schema the workflow
needs, and the check is there to catch exactly that before a demo.

The key goes in `.env` only. It is never logged, never returned by the API (settings mask it,
the preflight reports only whether it is present), and `probe()` replaces it with `***` in any
error it prints.

## What changes, honestly

- Replies come from the model instead of the templates: classification, the resolution plan and
  the drafted customer reply all become model output. Token usage appears in the workflow panel.
- `EMBEDDING_PROVIDER` stays `fake` unless you also set a real one. Knowledge search keeps
  working (the in-memory store and the keyword fallback), but ranking is weaker than with real
  embeddings. Switching embeddings is a separate step.
- Refunds and account changes still pause for human approval (`APPROVAL_REQUIRED_FOR_REFUNDS`),
  and the auto-send from step 3 still only sends replies that passed the risk gate.
- Costs: a demo run is six small calls per ticket. Keep the model small
  (`gemini-4-hydrogen`, `openai/gpt-oss-20b`) for the graduation demo, and watch the token
  counts the workflow panel already shows.
