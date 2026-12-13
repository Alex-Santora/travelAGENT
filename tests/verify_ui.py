"""Submit a flight-only chat via Streamlit and a real loopback FastAPI server.

Run from the repo root with python -m tests.verify_ui. The optional model double
only replaces the chat-completion HTTP transport. Kiwi always receives a fresh query.
"""

import argparse
import json
import os
import re
import socket
import threading
import time
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx
import uvicorn
from dotenv import dotenv_values
from streamlit.testing.v1 import AppTest


def model_double(request, trip, slices):
    """Synthetic tool choices for tests only. Never provides a fare or schedule time."""
    body = json.loads(request.content)
    assert str(request.url) == "https://api.groq.com/openai/v1/chat/completions"
    assert body["model"] == "openai/gpt-oss-20b" and body["tool_choice"] == "required"
    results = [m for m in body["messages"] if m["role"] == "tool"]
    if not results:
        name, args = "interpret_trip", trip
    elif len(results) == 1:
        assert results[-1]["tool_call_id"] == "test-0"
        name, args = "search_flights", {"adults": trip["adults"], "slices": slices}
    else:
        assert results[-1]["tool_call_id"] == "test-1"
        offers = json.loads(results[-1]["content"])
        items = []
        for ref, offer in offers.items():
            if not ref.startswith("E"):
                continue
            for leg in offer["slices"]:
                items.append(
                    {
                        "evidence": ref,
                        **{k: leg[k] for k in ("slice_index", "start", "end")},
                    }
                )
            if offer["ticket"] != "separate":
                break
        name, args = "finish", {"candidates": [{"items": items}]}
    assert name in {t["function"]["name"] for t in body["tools"]}
    call = {
        "id": f"test-{len(results)}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }
    return httpx.Response(
        200,
        json={
            "id": "fixture",
            "object": "chat.completion",
            "created": 1,
            "model": body["model"],
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls",
                    "message": {"role": "assistant", "tool_calls": [call]},
                }
            ],
        },
    )


@contextmanager
def streamlit_app(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        os.environ["TRAVEL_API_URL"] = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.1)
            assert server.started
            ui = AppTest.from_file(
                str(Path("app.py").resolve()), default_timeout=240
            ).run()
            yield ui
        finally:
            server.should_exit = True
            thread.join(timeout=10)


def run(args):
    key = os.getenv("GROQ_API_KEY") or dotenv_values(".env").get("GROQ_API_KEY")
    if not args.mock_model and not key:
        raise SystemExit("Live verification requires GROQ_API_KEY on the backend.")
    for name in list(os.environ):
        if name.endswith(("_API_KEY", "_ACCESS_TOKEN")) and name not in {
            "GROQ_API_KEY",
            "SERPAPI_API_KEY",
        }:
            del os.environ[name]
    os.environ["GROQ_API_KEY"] = "test-only" if args.mock_model else key
    from travel import llm
    from travel.api import app, health

    assert health()["provider"] == "groq"
    configured = [k for k, v in health()["configured"].items() if v]
    trip = {
        "origin": args.origin,
        "destinations": [args.destination],
        "adults": args.adults,
        "start": args.depart,
        "end": args.back or args.depart,
    }
    slices = [
        {
            "origin": args.origin,
            "destination": args.destination,
            "departure_date": args.depart,
        }
    ]
    if args.back:
        slices.append(
            {
                "origin": args.destination,
                "destination": args.origin,
                "departure_date": args.back,
            }
        )
    kind = "round-trip" if args.back else "one-way"
    prompt = (
        f"Search {kind} flights only for {args.adults} adults from {args.origin} to "
        f"{args.destination} departing {args.depart}"
    )
    if args.back:
        prompt += f" returning {args.back}"
    prompt += ". Exact airport codes. USD. Select the cheapest offer. No hotels or other research."
    if args.with_stay:
        prompt = (
            f"Plan a {kind} flight from {args.origin} to {args.destination} for {args.adults} adults "
            f"departing {args.depart} returning {args.back}. Include a hotel and a museum "
            "visit if available. Budget USD 1500."
        )
    with streamlit_app(app) as ui:
        if args.mock_model:
            real_client = llm.OpenAI

            def make_client(**kwargs):
                transport = httpx.MockTransport(lambda r: model_double(r, trip, slices))
                return real_client(
                    http_client=httpx.Client(transport=transport), **kwargs
                )

            with patch.object(llm, "OpenAI", make_client):
                ui.chat_input[0].set_value(prompt).run()
        else:
            ui.chat_input[0].set_value(prompt).run()
        assert not ui.exception
        turns = ui.session_state["turns"]
        if not turns:
            raise RuntimeError([e.value for e in ui.error])
        report = turns[-1][1]
        assert report["provider"] == "groq" and report["api_mode"] == "chat"
        assert report["model"] == "openai/gpt-oss-20b"
        events = [e for e in report["trace"] if e["tool"] == "search_flights"]
        assert any(
            e.get("actor") == "model"
            and e["inputs"] == {"slices": slices, "adults": args.adults}
            for e in events
        ), "Missing exact flight tool request"
        selected = report["selected"]
        visible = [m.value for m in ui.markdown]
        checks = {
            "model_provider": "test double" if args.mock_model else report["provider"],
            "ui": "Streamlit AppTest → FastAPI /plan/stream",
            "configured_credentials": [] if args.mock_model else configured,
            "steps": [
                {"tool": e["tool"], "state": e["state"]} for e in report["trace"]
            ],
            "provider_endpoint": "https://mcp.kiwi.com",
            "model": "TEST DOUBLE (no Groq request)"
            if args.mock_model
            else report["model"],
            "transport": report["api_mode"],
            "provider": "Kiwi.com live MCP",
            "prompt": prompt,
            "flight_events": events,
            "ledger": selected["costs"],
            "metric": {"label": ui.metric[0].label, "value": ui.metric[0].value},
        }
        if args.mock_model:
            for event in events:
                if event.get("actor") == "model":
                    event["actor"] = "model test double"
        if args.with_stay:
            checks["coverage"] = [
                g
                for g in selected["gaps"]
                if g.startswith(("Dated hotel rates", "Web research unavailable"))
            ]
            assert any(
                report["evidence"][c["evidence"]]["kind"] == "hotel"
                for c in selected["costs"]
            )
            assert "Flight price unavailable" not in selected["gaps"]
            assert "Duplicate flight slice" not in selected["issues"]
        if args.expect_unavailable:
            assert not selected["costs"] and selected["known_total"] is None
            assert selected["total_status"] == "incomplete"
            checks["display"] = next(
                m for m in visible if m == "• Flight price unavailable"
            )
        else:
            (entry,) = [
                c
                for c in selected["costs"]
                if report["evidence"][c["evidence"]]["kind"] == "flight"
            ]
            ref = entry["evidence"]
            row = report["evidence"][ref]
            assert row["provider"] == "Kiwi.com"
            assert len([i for i in selected["items"] if i["evidence"] == ref]) == len(
                slices
            )
            assert any(
                e.get("fares", {}).get(ref, {}).get("amount") == row["amount"]
                for e in events
            )
            assert entry["amount"] == row["amount"] and Decimal(
                row["amount"]
            ) == Decimal(entry["converted_party_cost"])
            assert ui.metric[0].value == f"USD {selected['known_total']}"
            checks["display"] = next(
                m
                for m in visible
                if f"Fare found at search time · USD {row['amount']}" in m
            )
            checks["lookup_utc"] = row["retrieved"]
            raw = row["details"]["provider_response"]
            assert raw["passengers"]["adults"] == args.adults
            assert raw["currency"] == entry["currency"]
            assert str(raw["itinerary"]["price"]) == entry["amount"]
            checks["provider_response_excerpt"] = raw
            # Only public Kiwi short links are safe for checked-in reports.
            if re.fullmatch(
                r"https://(?:www\.)?kiwi\.com/u/[a-zA-Z0-9_-]+", row["source"]
            ):
                checks["source_link"] = row["source"]
            checks["seller_host"] = urlsplit(row["source"]).hostname
            checks["segments"] = [
                s["marketing_carrier_flight_number"]
                for leg in row["details"]["slices"]
                for s in leg["segments"]
            ]
            assert any(row["source"] in m for m in visible)
        serialized = json.dumps(checks, indent=2)
        if not args.mock_model and key in serialized:
            raise RuntimeError("Refusing to output credentials.")
        print(serialized)
        if args.output:
            with Path(args.output).open("x", encoding="utf8") as f:
                json.dump(checks, f, indent=2)
                f.write("\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin", type=str.upper)
    parser.add_argument("destination", type=str.upper)
    parser.add_argument("depart")
    parser.add_argument("--back")
    parser.add_argument("--adults", type=int, default=2)
    parser.add_argument("--output")
    parser.add_argument("--mock-model", action="store_true")
    parser.add_argument("--with-stay", action="store_true")
    parser.add_argument("--expect-unavailable", action="store_true")
    options = parser.parse_args()
    if options.with_stay and not options.back:
        parser.error("--with-stay requires --back")
    if date.fromisoformat(options.depart) <= date.today():
        parser.error("Choose a future date")
    run(options)
