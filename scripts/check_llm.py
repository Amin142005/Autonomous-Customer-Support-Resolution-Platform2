"""Say exactly what the real-LLM setup needs, and prove the key works when there is one.

    python scripts/check_llm.py          # report only, never calls the provider
    python scripts/check_llm.py --call   # one real structured call: proves the whole path

Exit code 0 when a real provider is ready (or the fake provider is in use), 1 when a real
provider is configured but incomplete. The API key is never printed.
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.llm import is_fake_provider
from app.services.llm_status import llm_status, probe


async def _call() -> int:
    """Ask for the same structured shape the agents ask for. Text alone is not proof."""
    if is_fake_provider():
        print("LLM_PROVIDER=fake: nothing to call. Set a real provider first.")
        return 1
    print("calling the model once (structured output) ...")
    result = await probe()
    if not result["ok"]:
        print(f"the call failed: {result['error']}")
        return 1
    print(f"  answer   {result['answer']}")
    print(f"  tokens   {result['tokens']}")
    print(f"  duration {result['duration_ms']} ms")
    print("\nWORKING: the model answered in the schema the workflow uses.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--call", action="store_true", help="make one real structured call")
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
