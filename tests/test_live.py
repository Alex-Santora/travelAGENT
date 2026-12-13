"""Opt-in network tests. Provider tests require actual data, and never inject responses."""

import os
from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest

from travel.agent import plan
from travel.catalog import Providers
from travel.models import FX, Flight, PlacesQuery, Query, Route, Stay, Weather
from travel.request import Submission

pytestmark = pytest.mark.skipif(
    os.getenv("TRAVEL_LIVE_TESTS") != "1", reason="opt-in live calls"
)
POINT = {"latitude": 38.7223, "longitude": -9.1393}
NEXT = {"latitude": 38.7139, "longitude": -9.1335}


@pytest.fixture(autouse=True)
def two_keys(monkeypatch):
    for key in list(os.environ):
        if key.endswith(("_API_KEY", "_ACCESS_TOKEN")) and key not in {
            "GROQ_API_KEY",
            "SERPAPI_API_KEY",
        }:
            monkeypatch.delenv(key)
    for name in (
        "TRAVEL_LLM_PROVIDER",
        "TRAVEL_FLIGHT_PROVIDER",
        "TRAVEL_STAY_PROVIDER",
        "TRAVEL_MAP_PROVIDER",
        "GROQ_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize(
    "name,args,key",
    [
        (
            "search_web",
            Query(query="Lisbon airport official transport"),
            "SERPAPI_API_KEY",
        ),
        (
            "forecast",
            Weather(
                center=POINT, start=date.today(), end=date.today() + timedelta(days=2)
            ),
            None,
        ),
        ("resolve_location", Query(query="Lisbon"), None),
        (
            "search_places",
            PlacesQuery(
                query="Kiyomizu-dera Kyoto",
                center={"latitude": 35.01, "longitude": 135.77},
            ),
            None,
        ),
        ("get_route", Route(origin=POINT, destination=NEXT, mode="WALK"), None),
        (
            "search_places",
            PlacesQuery(
                query="museums in Lisbon", center=POINT, osm_tag="tourism:museum"
            ),
            None,
        ),
        ("currency_rate", FX(base="EUR", target="USD"), None),
        ("get_route", Route(origin=POINT, destination=NEXT, mode="DRIVE"), None),
        (
            "search_hotels",
            Stay(
                city="Lisbon, Portugal",
                center=POINT,
                check_in=date.today() + timedelta(days=60),
                check_out=date.today() + timedelta(days=62),
                adults=1,
            ),
            "SERPAPI_API_KEY",
        ),
    ],
)
def test_provider(name, args, key, monkeypatch):
    if key and not os.getenv(key):
        pytest.skip("Missing " + key)
    with httpx.Client(timeout=25) as http:
        rows = getattr(Providers(http), name)(args)
        assert rows and all(row.retrieved for row in rows)
        if name == "search_hotels":
            assert all(
                r.amount and r.source and r.details["check_in"] == str(args.check_in)
                for r in rows
            )


def test_groq_flight_loop(monkeypatch):
    if not os.getenv("GROQ_API_KEY"):
        pytest.skip("Missing GROQ_API_KEY")
    start = date.today() + timedelta(days=65)
    end = start + timedelta(days=4)
    report = plan(
        Submission(
            prompt=(
                f"Search round-trip flights only for 2 adults from STN to DUB departing {start} "
                f"returning {end}. Exact airports. Select one offer in USD. No other research."
            )
        )
    )
    assert report["provider"] == "groq" and report["model"] == "openai/gpt-oss-20b"
    assert report["api_mode"] == "chat"
    assert any(
        e["tool"] == "search_flights" and e.get("actor") == "model"
        for e in report["trace"]
    )
    assert any(
        e["tool"] == "finish" and e["state"] == "validating" for e in report["trace"]
    )
    selected = report["selected"]
    assert len(selected["costs"]) == 1
    cost = selected["costs"][0]
    offer = report["evidence"][cost["evidence"]]
    assert offer["provider"] == "Kiwi.com" and offer["details"]["adults"] == 2
    assert len(offer["details"]["slices"]) == 2
    assert Decimal(cost["converted_party_cost"]) == Decimal(offer["amount"])


def test_serpapi_round_trip_without_duffel(monkeypatch):
    monkeypatch.setenv("TRAVEL_FLIGHT_PROVIDER", "serpapi")
    if not os.getenv("SERPAPI_API_KEY"):
        pytest.skip("Missing SERPAPI_API_KEY")
    monkeypatch.delenv("DUFFEL_ACCESS_TOKEN", raising=False)
    start = date.today() + timedelta(days=60)
    flight = Flight(
        adults=2,
        slices=[
            {"origin": "JFK", "destination": "MIA", "departure_date": start},
            {
                "origin": "MIA",
                "destination": "JFK",
                "departure_date": start + timedelta(days=5),
            },
        ],
    )
    with httpx.Client(timeout=25) as http:
        providers = Providers(http)
        assert providers.search_airports(Query(query="New York City"))
        rows = providers.search_flights(flight)
        assert rows and rows[0].price_status == "published"
        assert len(rows[0].details["slices"]) == 2
