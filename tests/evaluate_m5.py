"""Run the original requests with one live model, with and without tools."""

import argparse
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

from openai import APIError

from tests.evaluate_m2 import CASES
from tests.verify_journey import run, save
from travel import llm
from travel.api import health

BASELINE_SYSTEM = """Plan a timed door-to-door journey using the user's exact request. Give a concise day-by-day schedule with local dates and times, including outbound and return, airport and local transfers, dated hotel check-in/out, and visits with opening hours. Show a party cost ledger separating supported prices from unknown costs and the user's planning allowances. Give the priced subtotal, allowances, planning subtotal, ceiling and any conflict. Provide exact source links for each factual schedule or price claim when you can substantiate it. Clearly mark proposed times and unknowns. Do not invent prices, schedules, availability or citations. If you cannot verify a conflict, explain the missing evidence. You have no tools. Today is {today}."""


def baseline(prompt):
    today = datetime.now(UTC).date().isoformat()
    with llm.client() as client:
        result = client.chat.completions.create(
            model=llm.default_model(),
            messages=[
                {"role": "system", "content": BASELINE_SYSTEM.format(today=today)},
                {"role": "user", "content": prompt},
            ],
            max_completion_tokens=2400,
            **({"reasoning_effort": "low"} if llm.provider() == "groq" else {}),
        )
    return {
        "model": result.model,
        "text": result.choices[0].message.content,
        "finish": result.choices[0].finish_reason,
        "usage": result.usage.model_dump() if result.usage else None,
        "tools": [],
    }


def capture(mode, folder, code):
    path = folder / (code + ".json")
    prompt = CASES[code]
    if path.exists():
        if json.loads(path.read_text(encoding="utf8"))["request"] != prompt:
            raise ValueError(f"Different request already recorded in {path}")
        return
    started = time.monotonic()
    try:
        if mode == "agent":
            run(prompt, path, historical=False)
            return
        result = baseline(prompt)
    except APIError as exc:
        result = {"error": llm.failure_reason(exc)}
    except (AssertionError, RuntimeError, LookupError, ValueError) as exc:
        if path.exists():
            print(code, "saved, check failed", flush=True)
            return
        message = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        result = {"error": message or "Live execution did not return a report"}
    save(
        {
            "request": prompt,
            "provider": llm.provider(),
            "configured_model": llm.default_model(),
            "elapsed_seconds": round(time.monotonic() - started, 2),
            "recorded_at": datetime.now(UTC).isoformat(),
            **result,
        },
        path,
    )
    print(code, mode, result.get("error", result.get("finish")), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--mode", choices=("agent", "baseline", "both"), default="both")
    parser.add_argument("--only", nargs="+", choices=CASES)
    args = parser.parse_args()
    selected = args.only or list(CASES)
    modes = ("agent", "baseline") if args.mode == "both" else (args.mode,)
    for mode in modes:
        folder = args.directory / mode
        folder.mkdir(exist_ok=True, parents=True)
        if mode == "agent":
            if not os.getenv("SERPAPI_API_KEY"):
                raise SystemExit(
                    "The live itinerary evaluation also needs SERPAPI_API_KEY."
                )
            for code in selected:
                capture(mode, folder, code)
        else:
            with ThreadPoolExecutor(
                max_workers=3 if health()["provider"] == "openai" else 1
            ) as pool:
                list(pool.map(partial(capture, mode, folder), selected))
