"""Opt-in evaluation, with independent requests and a same-model no-tool comparison."""

import argparse
import json
import os
import time
from pathlib import Path

from openai import APIError

from tests.verify_journey import DOMESTIC, REQUESTS, run

# Prospective cases. Inventory and budget fit are outcomes, never fixture truths.
ROUTES = [
    ("Seattle (SEA)", "San Francisco (SFO)", "03-02", "03-05"),
    ("San Francisco (SFO)", "Las Vegas (LAS)", "03-02", "03-05"),
    ("Los Angeles (LAX)", "San Francisco (SFO)", "04-06", "04-09"),
    ("Seattle (SEA)", "Las Vegas (LAS)", "03-16", "03-19"),
    ("San Francisco (SFO)", "Seattle (SEA)", "04-13", "04-15"),
    ("San Diego (SAN)", "Las Vegas (LAS)", "04-20", "04-23"),
    ("Boston (BOS)", "Washington (DCA)", "05-04", "05-08"),
    ("Las Vegas (LAS)", "San Francisco (SFO)", "04-27", "04-30"),
]
CASES = {
    f"F{i}": DOMESTIC.replace("Seattle (SEA) to San Francisco (SFO)", f"{src} to {dst}")
    .replace("03-02", start)
    .replace("03-05", end)
    for i, (src, dst, start, end) in enumerate(ROUTES, 1)
}
CASES.update(
    {
        "C1": REQUESTS["conflict"],
        "C2": CASES["F2"].replace("USD 2000", "USD 10"),
        "C3": CASES["F5"].replace("USD 2000", "USD 50"),
        "C4": CASES["F7"].replace("USD 2000", "USD 75"),
    }
)


def compare(prompt):
    from travel import llm

    started = time.monotonic()
    with llm.client() as client:
        result = client.chat.completions.create(
            model=llm.default_model(),
            messages=[
                {
                    "role": "system",
                    "content": "Plan a timed journey including door-to-door transfers, travel, lodging, venue hours and a sourced budget. Preserve hard constraints. Flag gaps. Never invent prices or estimate airfare. Separate traveler reserves from prices. Explain conflicts. Be concise.",
                },
                {"role": "user", "content": prompt},
            ],
            reasoning_effort="low",
            max_completion_tokens=1100,
        )
    return {
        "prompt": prompt,
        "model": result.model,
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "text": result.choices[0].message.content,
        "finish": result.choices[0].finish_reason,
        "usage": result.usage.total_tokens,
    }


def evaluate(folder, only=None):
    for name in list(os.environ):
        if name.endswith(("_API_KEY", "_ACCESS_TOKEN")) and name not in {
            "GROQ_API_KEY",
            "SERPAPI_API_KEY",
        }:
            del os.environ[name]
    from travel.api import health

    assert all(health()["configured"].values())
    folder.mkdir(exist_ok=True, parents=True)
    last = 0
    for code, prompt in CASES.items():
        if only and code not in only:
            continue
        path = folder / (code + ".json")
        if path.exists():
            assert json.loads(path.read_text(encoding="utf8"))["request"] == prompt
        else:
            if last:
                time.sleep(max(0, 43 - (time.monotonic() - last)))
            started = last = time.monotonic()
            try:
                run(prompt, path)
            except (AssertionError, RuntimeError, KeyError) as exc:
                if not path.exists():
                    path.write_text(
                        json.dumps(
                            {
                                "request": prompt,
                                "error": type(exc).__name__,
                                "reason": "Model quota"
                                if "429" in str(exc)
                                else "No report returned",
                                "elapsed_seconds": round(time.monotonic() - started, 2),
                            }
                        ),
                        encoding="utf8",
                    )
                print(code, "Check incomplete", type(exc).__name__)
                if "per day" in str(exc):
                    raise SystemExit(
                        "Daily quota reached. Retry with a new output directory after replenishment."
                    ) from None
        print(code, "recorded", flush=True)
    if only:
        return
    if last:
        time.sleep(35)
    baseline = folder / "standalone.json"
    results = (
        json.loads(baseline.read_text(encoding="utf8")) if baseline.exists() else {}
    )
    for code, prompt in CASES.items():
        if code in results:
            continue
        for attempt in range(2):
            try:
                results[code] = compare(prompt)
                break
            except APIError as exc:
                from travel.llm import failure_reason

                print(code, failure_reason(exc), flush=True)
                if (
                    exc.status_code != 429
                    or attempt
                    or "per day" in failure_reason(exc)
                ):
                    raise SystemExit(
                        "Comparison incomplete. Resume this directory after provider recovery."
                    ) from None
                time.sleep(25)
        print(code, "standalone", results[code]["usage"], flush=True)
        body = json.dumps(results, indent=2, ensure_ascii=False)
        if any(os.environ.get(k) in body for k in ("GROQ_API_KEY", "SERPAPI_API_KEY")):
            raise RuntimeError("Refusing to write credentials.")
        baseline.write_text(body, encoding="utf8")
        time.sleep(11)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--only", nargs="+", choices=CASES)
    args = parser.parse_args()
    evaluate(args.directory, args.only)
