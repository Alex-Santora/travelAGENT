"""Synthetic provider responses exercise parsing only. No live fare claims."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from travel import llm
from travel.agent import Session, include_ticket
from travel.catalog import Providers, Unavailable
from travel.fares import discard_expired
from travel.models import Candidate, Flight, Query, Trip
from travel.optimize import evaluate

START = datetime.now(UTC).date() + timedelta(days=60)
END = START + timedelta(days=4)
LEGS = [
    {"origin": "STN", "destination": "DUB", "departure_date": START},
    {"origin": "DUB", "destination": "STN", "departure_date": END},
]
TRIP = Trip(origin="London", destinations=["Dublin"], start=START, end=END, adults=2)


def leg(i):
    src, dst, day = LEGS[i].values()
    seg = {
        "from": src,
        "to": dst,
        "departureTime": f"{day}T12:00:00",
        "arrivalTime": f"{day}T13:20:00",
        "durationSeconds": 4800,
        "carrierName": "Test Airline",
        "flightNumber": f"ZZ{i}",
    }
    return {**seg, "segments": [seg]}


def response_data(out=0, back=False):
    offer = {
        "tripType": "return" if back else "oneway",
        "price": 123.45,
        "priceFormatted": "123.45 USD",
        "bookingUrl": "https://kiwi.com/booking/test",
        "outbound": leg(out),
        "inbound": leg(1) if back else None,
    }
    return {
        "currency": "USD",
        "passengers": {"adults": 2, "children": 0, "infants": 0},
        "itineraries": [offer],
    }


@pytest.fixture(autouse=True)
def keyless(monkeypatch):
    for var in (
        "OPENAI_API_KEY",
        "DUFFEL_ACCESS_TOKEN",
        "SERPAPI_API_KEY",
        "GOOGLE_MAPS_API_KEY",
        "TRAVEL_FLIGHT_PROVIDER",
        "TRAVEL_LLM_PROVIDER",
        "GROQ_MODEL",
    ):
        monkeypatch.delenv(var, raising=False)


def lookup(reply, back=False):
    def handler(req):
        assert req.url.host == "mcp.kiwi.com" and "authorization" not in req.headers
        rpc = json.loads(req.content)
        assert rpc["params"]["name"] == "search-flight"
        args = rpc["params"]["arguments"]
        assert args["adults"] == 2 and args["currency"] == "USD"
        result = reply(args)
        message = {"id": rpc["id"], "result": {"structuredContent": result}}
        return httpx.Response(
            200,
            text=f"event: message\ndata: {json.dumps(message)}\n\n",
            headers={"Content-Type": "text/event-stream"},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        return Providers(client).search_flights(
            Flight(slices=LEGS if back else LEGS[:1], adults=2)
        )


def budget(rows, trip=TRIP):
    evidence = {str(i): r for i, r in enumerate(rows)}
    slots = [
        {
            "evidence": k,
            "slice_index": i,
            "start": f"{START}T00:00Z",
            "end": f"{START}T01:00Z",
        }
        for k, r in evidence.items()
        for i in range(len(r.details["slices"]))
    ]
    return evaluate(Candidate(items=slots), trip, evidence)


@pytest.mark.parametrize("back", [False, True])
def test_party_fare_and_exact_dates(back):
    def reply(args):
        assert args["departureDate"] == START.strftime("%d/%m/%Y")
        assert args.get("returnDate") == (END.strftime("%d/%m/%Y") if back else None)
        return response_data(back=back)

    (row,) = lookup(reply, back)
    assert row.amount == Decimal("123.45") and row.basis == "party total"
    assert row.source == "https://kiwi.com/booking/test"
    ledger = budget([row])
    assert len(ledger["items"]) == 1 + back
    assert ledger["known_total"] == "123.45" and len(ledger["costs"]) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"price": None},
        {"price": "typically 99"},
        {"price": 0},
        {"price": True},
        {"priceFormatted": "123 EUR"},
        {"bookingUrl": "https://kiwi.com.example.com/test"},
        {"outbound": leg(1)},
        {"tripType": "return"},
        {"inbound": leg(1)},
    ],
)
def test_invalid_fares_excluded(change):
    data = response_data()
    data["itineraries"][0].update(change)
    assert lookup(lambda _: data) == []


def test_wrong_passengers_and_departure_date():
    data = response_data()
    data["passengers"]["adults"] = 1
    assert lookup(lambda _: data) == []
    data = response_data()
    data["itineraries"][0]["outbound"]["segments"][0]["departureTime"] = (
        f"{END}T12:00:00"
    )
    assert lookup(lambda _: data) == []


@pytest.mark.parametrize("missing", [True, False])
def test_no_combined_fare_returns_separate_tickets(missing):
    def reply(args):
        inbound = args["flyFrom"] == "DUB"
        if "returnDate" in args or (missing and inbound):
            return response_data() | {"itineraries": []}
        return response_data(int(inbound))

    rows = lookup(reply, True)
    assert len(rows) == (1 if missing else 2)
    assert all(r.details["ticket"] == "separate" for r in rows)
    report = budget(rows)
    assert len(report["costs"]) == len(rows)
    assert report["total_status"] == "incomplete"
    assert any("Combined itinerary fare unavailable" in x for x in report["gaps"])


def test_stale_unverified_and_wrong_party_never_billed():
    (row,) = lookup(lambda _: response_data())
    for update in [
        {"retrieved": datetime.now(UTC) - timedelta(minutes=6)},
        {"price_status": "estimate"},
        {"provider": "fixture"},
        {"basis": "unknown"},
        {"details": row.details | {"expires_at": "2000-01-01T00:00:00Z"}},
    ]:
        assert budget([row.model_copy(update=update)])["known_total"] is None
    assert not budget([row], TRIP.model_copy(update={"adults": 3}))["costs"]
    session = Session()
    session.evidence["E1"] = row
    session.cache["flight"] = ["E1"]
    session.prune()
    assert not session.evidence and not session.cache


def test_offer_expiring_during_repair_cannot_survive_in_report():
    (row,) = lookup(lambda _: response_data())
    result = {
        "trip": TRIP.model_dump(mode="json"),
        "selected": budget([row]),
        "alternatives": [],
    }
    assert result["selected"]["costs"]
    row.retrieved -= timedelta(minutes=6)
    evidence = {"0": row}
    trace = [{"fares": {"0": {"amount": "123.45"}}}]
    discard_expired(result, evidence, trace)
    assert not evidence and not trace[0]["fares"]
    assert not result["selected"]["costs"] and result["selected"]["known_total"] is None
    assert result["selected"]["total_status"] == "incomplete"


def test_groq_no_openai_lookup(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-only")
    assert llm.default_model() == "openai/gpt-oss-20b"
    with llm.client() as ai, httpx.Client() as client:
        assert ai.base_url.host == "api.groq.com"
        service = Providers(client, ai)
        assert service.unavailable_tools() == {
            "search_hotels",
            "search_published_hotels",
            "search_web",
        }
        monkeypatch.setenv("OPENAI_API_KEY", "unused-test-key")
        with pytest.raises(Unavailable, match="Web research unavailable"):
            service.search_web(Query(query="Timetable"))
        monkeypatch.setenv("SERPAPI_API_KEY", "unused-test-key")
        assert not service.unavailable_tools()
        assert (
            service.search_airports(Query(query="STN"))[0].details["iata_code"] == "STN"
        )


def test_partial_ticket_selection_restores_the_return_once():
    (row,) = lookup(lambda _: response_data(back=True), back=True)
    items = []
    include_ticket(items, "E1", row)
    items.pop()
    include_ticket(items, "E1", row)
    items.append(items[-1].model_copy())
    include_ticket(items, "E1", row)
    assert [s.slice_index for s in items] == [0, 1]
    assert items[1].start.date() == END
    candidate = Candidate(
        items=items,
        gaps=["Flight price unavailable", "Estimated airfare $450", "Hotel cost"],
    )
    result = evaluate(candidate, TRIP, {"E1": row})
    assert result["known_total"] == "123.45" and result["total_status"] == "partial"
    assert "Hotel cost" in result["gaps"]
    assert "Flight price unavailable" not in result["gaps"]
    assert "Estimated airfare $450" not in result["gaps"]


def test_groq_budget_is_numeric_or_null():
    from travel.models import Interpretation

    schema = llm.compact_schema(
        {"name": "interpret_trip", "parameters": Interpretation.model_json_schema()}
    )
    choices = schema["parameters"]["properties"]["budget"]["anyOf"]
    assert {c["type"] for c in choices} == {"number", "null"}
