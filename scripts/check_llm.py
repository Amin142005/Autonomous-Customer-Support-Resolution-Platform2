"""Say exactly what the real-LLM setup needs, and prove the key works when there is one.

    python scripts/check_llm.py          # report only, never calls the provider
    python scripts/check_llm.py --call   # one real structured call: proves the whole path
    python scripts/check_llm.py --models # list the model ids this key can use

Exit code 0 when a real provider is ready (or the fake provider is in use), 1 when a real
provider is configured but incomplete. The API key is never printed.
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.config import get_settings
from app.core.llm import is_fake_provider
from app.services.llm_status import llm_status, model_hint, model_ids, probe


async def _call() -> int:
    """Ask for the same structured shape the agents ask for. Text alone is not proof."""
    if is_fake_provider():
        print("LLM_PROVIDER=fake: nothing to call. Set a real provider first.")
        return 1
    print("calling the model once (structured output) ...")
    result = await probe()
    if not result["ok"]:
        print(f"the call failed: {result['error']}")
        error = str(result["error"])
        if "NotFound" in error or "404" in error:
            await _diagnose_404()
        return 1
    print(f"  answer   {result['answer']}")
    print(f"  tokens   {result['tokens']}")
    print(f"  duration {result['duration_ms']} ms")
    print("\nWORKING: the model answered in the schema the workflow uses.")
    return 0


async def _models() -> int:
    """Ask the endpoint which ids this key can use. This is the fix for a "model not found"."""
    import httpx

    settings = get_settings()
    key = settings.llm_api_key.get_secret_value()
    if not key:
        print("no LLM_API_KEY set: nothing to list.")
        return 1
    base = (settings.openai_base_url or "https://api.openai.com/v1").rstrip("/")
    print(f"GET {base}/models")
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(
                base + "/models", headers={"authorization": f"Bearer {key}"}
            )
    except Exception as exc:  # noqa: BLE001 - a network problem is the answer here
        print(f"the list failed: {type(exc).__name__}")
        return 1
    if response.status_code != 200:
        print(f"the list failed: HTTP {response.status_code}")
        return 1

    ids = model_ids(response.json())
    print(f"{len(ids)} ids available to this key:")
    for model in ids:
        print(f"  {model}")
    embeddings = [model for model in ids if "embedding" in model]
    if embeddings:
        print("\nfor EMBEDDING_MODEL: " + ", ".join(embeddings))

    wanted = settings.llm_model.strip()
    if not wanted:
        print("\nLLM_MODEL is empty: copy one of the ids above into .env.")
        return 0
    if wanted in ids:
        print(f"\nLLM_MODEL={wanted} is available.")
        return 0
    print(f"\nLLM_MODEL={wanted} is NOT available.")
    print(model_hint(ids, wanted))
    return 1


async def _diagnose_404() -> None:
    """A 404 does not say which layer failed. One plain-text call separates the two cases."""
    import httpx

    settings = get_settings()
    key = settings.llm_api_key.get_secret_value()
    if not key:
        return
    base = (settings.openai_base_url or "https://api.openai.com/v1").rstrip("/")
    model = settings.llm_model.strip().removeprefix("models/")
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 5,
    }
    print("\nchecking which layer failed (plain text, no schema) ...")
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                base + "/chat/completions",
                headers={"authorization": f"Bearer {key}"},
                json=payload,
            )
    except Exception as exc:  # noqa: BLE001 - the network problem is the answer
        print(f"  the plain call also failed: {type(exc).__name__}")
        return
    if response.status_code == 200:
        print("  plain text works: the model id and the key are fine.")
        print("  So the endpoint rejected the structured-output request (response_format).")
        print("  Try a model that supports tools/json schema on this endpoint, or Groq/OpenRouter.")
    elif response.status_code == 404:
        print("  plain text is 404 too: this endpoint does not serve that model id.")
        print("  List the ids it does serve, and copy one exactly:")
        print("    python scripts/check_llm.py --models")
    elif response.status_code in (401, 403):
        print(f"  the key was rejected (HTTP {response.status_code}).")
    else:
        print(f"  the plain call returned HTTP {response.status_code}.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--call", action="store_true", help="make one real structured call")
    parser.add_argument("--models", action="store_true", help="list the model ids this key can use")
    args = parser.parse_args()

    if args.models:
        return asyncio.run(_models())

    status = llm_status()
    print(f"provider : {status['provider']}")
    print(f"model    : {status['model'] or '-'}")
    if status["openai_base_url"]:
        print(f"base url : {status['openai_base_url']}")
    print(f"mode     : {status['mode']} ({'ready' if status['ready'] else 'not ready'})")
    if status["missing"]:
        print("missing  :")
        for item in status["missing"]:
            print(f"  - {item}")
    print(f"note     : {status['note']}")
    if status["provider"] == "fake":
        print("\neasiest real setup - pick one and put it in .env:")
        for name, recipe in status["recipes"].items():
            print(f"\n[{name}]")
            for key, value in recipe.items():
                print(f"  {key}={value}")
        if args.call:
            print(
                "\n--call needs a real provider: set one of the blocks above in .env, restart, retry."
            )
            return 1
        return 0
    if not status["ready"]:
        return 1
    return asyncio.run(_call()) if args.call else 0


if __name__ == "__main__":
    sys.exit(main())
