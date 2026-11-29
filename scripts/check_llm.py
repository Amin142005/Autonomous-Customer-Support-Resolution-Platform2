"""Say exactly what the real-LLM setup needs, and prove the key works when there is one.

    python scripts/check_llm.py          # report only, never calls the provider
    python scripts/check_llm.py --call   # one tiny real call, prints the reply and latency

Exit code 0 when a real provider is ready (or the fake provider is in use), 1 when a real
provider is configured but incomplete. The API key is never printed.
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.llm import LLMError, get_llm, is_fake_provider
from app.services.llm_status import llm_status


async def _call() -> int:
    if is_fake_provider():
        print("LLM_PROVIDER=fake: nothing to call. Set a real provider first.")
        return 1
    try:
        model = get_llm()
    except LLMError as exc:
        print(f"cannot build the model: {exc}")
        return 1
    started = time.monotonic()
    try:
        reply = await model.ainvoke("Reply with the single word: ready")
    except Exception as exc:  # noqa: BLE001 - surface the provider's own error text
        print(f"the provider rejected the call: {type(exc).__name__}: {exc}")
        return 1
    ms = int((time.monotonic() - started) * 1000)
    text = reply.content if isinstance(reply.content, str) else str(reply.content)
    print(f"reply: {text.strip()[:200]!r} ({ms} ms)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--call", action="store_true", help="make one tiny real call")
    args = parser.parse_args()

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
        return 0
    if not status["ready"]:
        return 1
    return asyncio.run(_call()) if args.call else 0


if __name__ == "__main__":
    sys.exit(main())
