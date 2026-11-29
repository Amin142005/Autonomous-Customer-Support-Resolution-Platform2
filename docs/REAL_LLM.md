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

Put the block in `.env`, then restart the backend. All three options below are
OpenAI-protocol providers except Google, which uses its own package.

| | OpenRouter | Groq | Google AI Studio |
|---|---|---|---|
| `LLM_PROVIDER` | `openai` | `openai` | `google_genai` |
| `OPENAI_BASE_URL` | `https://openrouter.ai/api/v1` | `https://api.groq.com/openai/v1` | - |
| `LLM_MODEL` | `openai/gpt-4o-mini` | `llama-3.3-70b-versatile` | `gemini-2.0-flash` |
| `LLM_API_KEY` | `sk-or-...` | `gsk_...` | `AIza...` |
| package | `uv sync --extra openai` | `uv sync --extra openai` | `uv sync --extra google_genai` |

The key goes in `.env` only. It is never logged, never returned by the API (settings mask it,
the preflight reports only whether it is present).

## What changes, honestly

- Replies come from the model instead of the templates: classification, the resolution plan and
  the drafted customer reply all become model output. Token usage appears in the workflow panel.
- `EMBEDDING_PROVIDER` stays `fake` unless you also set a real one. Knowledge search keeps
  working (the in-memory store and the keyword fallback), but ranking is weaker than with real
  embeddings. Switching embeddings is a separate step.
- Refunds and account changes still pause for human approval (`APPROVAL_REQUIRED_FOR_REFUNDS`),
  and the auto-send from step 3 still only sends replies that passed the risk gate.
- Costs: a demo run is a handful of small calls per ticket. Keep the model small
  (`gpt-4o-mini`, `llama-3.3-70b-versatile`, `gemini-2.0-flash`) for the graduation demo.
