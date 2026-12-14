"""Run fresh hosted journeys through the unmodified Streamlit chat and FastAPI."""

import argparse
import itertools
import json
import os
import re
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

from tests.verify_ui import streamlit_app

RESERVES = (
    " My planning allowances are USD 65 per person per day for food, USD 55 per ride,"
    " USD 40 per visit and USD 150 for contingency."
)
DOMESTIC = (
    "Plan a round trip for one adult from Seattle (SEA) to San Francisco (SFO) "
    "departing 2027-03-02 returning 2027-03-05. Budget USD 2000. "
    "Include both flights, a hotel, city center airport access at both ends, "
    "car transfers and daily museum sightseeing where time permits." + RESERVES
)
REQUESTS = {
    "domestic": DOMESTIC,
    "conflict": DOMESTIC.replace("USD 2000", "USD 25"),
    "lisbon-madrid": (
        "Plan one adult's trip from London to Lisbon and Madrid. "
        "Three separate flights: STN to LIS departing 2027-03-09, LIS to MAD on 2027-03-12, "
        "MAD to STN returning 2027-03-15. Budget USD 3000. Include hotels, "
        "car transfers from and to each airport, city center airport access, "
        "daily museum sightseeing where time permits. Research intercity options."
        + RESERVES
    ),
}


def verify(report):
    selected = report["selected"]
    rows = report["evidence"]
    items = selected["items"]
    assert any(
        e.get("actor") == "model" and e["tool"] == "search_flights"
        for e in report["trace"]
    )
    assert any(
        e.get("actor") == "model" and e["tool"] == "assemble_journey"
        for e in report["trace"]
    )
    assert report["api_mode"] == "chat" and report["model"] == "openai/gpt-oss-20b"
    assert all(rows[i["evidence"]]["source"] for i in items)
    assert all(
        datetime.fromisoformat(i["start"]) < datetime.fromisoformat(i["end"])
        for i in items
    )
    timed = [i for i in items if i["kind"] != "hotel"]
    assert all(
        datetime.fromisoformat(a["end"]) <= datetime.fromisoformat(b["start"])
        for a, b in itertools.pairwise(timed)
    )
    tickets = {i["evidence"] for i in items if i["kind"] == "flight"}
    costs = selected["costs"]
    assert all(sum(c["evidence"] == ref for c in costs) == 1 for ref in tickets)
    assert sum(Decimal(c["converted_party_cost"]) for c in costs) == Decimal(
        selected["known_total"]
    )
    assert Decimal(selected["known_total"]) + sum(
        Decimal(r["amount"]) for r in selected["reserves"]
    ) == Decimal(selected["planning_subtotal"])
    assert len([i for i in items if i["kind"] == "hotel"]) == len(
        report["trip"]["destinations"]
    )
    assert not [x for x in selected["issues"] if not ("budget" in x or "Conflict" in x)]
    if RESERVES.strip() in report["request"]:
        from tests.audit_m2 import audit

        audit(report)


def save(report, output):
    for row in report.get("evidence", {}).values():
        link = row["source"]
        if link and (row["kind"] == "web" or row["kind"] == "hotel"):
            row["source"] = urlsplit(link)._replace(query="", fragment="").geturl()
        if row["provider"] == "Kiwi.com" and not re.fullmatch(
            r"https://(?:www\.)?kiwi\.com/u/[\w-]+", link or ""
        ):
            row["source"] = None
    data = json.dumps(report, indent=2, ensure_ascii=False)
    secrets = [
        v
        for k, v in {**dotenv_values(".env"), **os.environ}.items()
        if k.endswith(("_API_KEY", "_ACCESS_TOKEN")) and v
    ]
    if any(v in data for v in secrets) or re.search(
        r"(?i)(api_key=|authorization:|bearer |gsk_|sk-proj-)", data
    ):
        raise RuntimeError("Refusing to save sensitive data")
    with Path(output).open("x", encoding="utf8") as file:
        file.write(data + "\n")


def run(prompt, output, historical=True):
    for key in list(os.environ):
        if (
            historical
            and key.endswith(("_API_KEY", "_ACCESS_TOKEN"))
            and key
            not in {
                "GROQ_API_KEY",
                "SERPAPI_API_KEY",
            }
        ):
            del os.environ[key]
    from travel.api import app, health

    if historical:
        assert all(health()["configured"].values())
    with streamlit_app(app) as ui:
        started = time.monotonic()
        ui.chat_input[0].set_value(prompt).run()
        elapsed = round(time.monotonic() - started, 2)
        assert not ui.exception
        if not ui.session_state["turns"]:
            message = " ".join(e.value for e in ui.error)
            if not historical:
                save(
                    {
                        "request": prompt,
                        "error": message or "No report returned",
                        "elapsed_seconds": elapsed,
                        "trace": ui.session_state["last_steps"],
                        "provider": health()["provider"],
                        "model": health()["model"],
                    },
                    output,
                )
            raise RuntimeError(message)
        report = ui.session_state["turns"][-1][1].copy()
        report.pop("conversation")
        report.update(
            request=prompt,
            ui="Streamlit AppTest → FastAPI /plan/stream",
            elapsed_seconds=elapsed,
            credentials=list(health()["configured"]),
            metrics=[m.value for m in ui.metric],
        )
        if not historical:
            from datetime import UTC

            report["recorded_at"] = datetime.now(UTC).isoformat()
        save(report, output)
        print(
            elapsed,
            [
                (e["tool"], e.get("count", e.get("message", e["state"])))
                for e in report["trace"]
                if e["state"] != "started"
            ],
        )
        print(report.get("question"), report.get("trip"))
        if "selected" in report:
            choice = report["selected"]
            print(choice["issues"], choice["gaps"], choice["known_total"])
            assert ui.metric[0].value == f"{choice['currency']} {choice['known_total']}"
        if historical:
            verify(report)
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=REQUESTS)
    parser.add_argument("output")
    parser.add_argument("--prompt")
    args = parser.parse_args()
    result = run(args.prompt or REQUESTS[args.case], args.output)
    if args.case == "conflict":
        assert any("exceed" in issue for issue in result["selected"]["issues"])
    else:
        assert not result["selected"]["issues"]
