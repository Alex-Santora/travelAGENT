"""Frozen, redacted evidence used exclusively by offline tests."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from tests.audit_m2 import audit
from travel import fares
from travel.catalog import Providers, Unavailable, weekly_periods
from travel.models import Candidate, Evidence, Finish, Slot, Stay, Trip
from travel.optimize import evaluate, optimize
from travel.schedule import inside_hours

ROOT = Path(__file__).resolve().parents[1] / "evidence"


def load(name):
    return json.loads((ROOT / name).read_text(encoding="utf8"))


@pytest.mark.parametrize(
    "name", ["evaluation/F1.json", "evaluation/C1.json", "review-lisbon-madrid.json"]
)
def test_live_snapshot(name):
    report = load(name)
    result = audit(report)
    if "lisbon" in name:
        assert result["route"] == [("STN", "LIS"), ("LIS", "MAD"), ("MAD", "STN")]
        assert result["visits"] == {"Lisbon": 3, "Madrid": 3}
        assert len(report["selected"]["costs"]) == 5
    elif "F1" in name:
        assert result["route"] == [("SEA", "SFO"), ("SFO", "SEA")]
        assert len(report["selected"]["costs"]) == 2
        assert not report["selected"]["issues"]
    else:
        assert all(
            any("exceed" in issue for issue in choice["issues"])
            for choice in [report["selected"], *report["alternatives"]]
        )


def proposal(snapshot):
    return Candidate(
        items=[
            Slot(
                evidence=i["evidence"],
                start=i["start"],
                end=i["end"],
                slice_index=i.get("slice_index", 0),
            )
            for i in snapshot["items"]
        ]
    )


def freeze_snapshot(monkeypatch, code):
    raw = load(f"evaluation/{code}.json")
    rows = {k: Evidence.model_validate(v) for k, v in raw["evidence"].items()}
    # Test the recorded proposals at the original retrieval time. Production
    # freshness checks must never accept a stored quote as a new price.
    instant = max(r.retrieved for r in rows.values())

    class SnapshotTime(datetime):
        @classmethod
        def now(cls, tz=UTC):
            return instant.astimezone(tz)

    monkeypatch.setattr(fares, "datetime", SnapshotTime)
    monkeypatch.delenv("TRAVEL_AIRPORT_MINUTES", raising=False)
    monkeypatch.delenv("TRAVEL_ARRIVAL_MINUTES", raising=False)
    return raw, rows, Trip.model_validate(raw["trip"])


@pytest.fixture
def frozen(monkeypatch):
    return freeze_snapshot(monkeypatch, "F1")


@pytest.mark.parametrize("code", ["F3", "F7", "C2"])
def test_corrected_constraints_on_recorded_schedule(monkeypatch, code):
    from travel.request import explicit_budget

    raw, rows, trip = freeze_snapshot(monkeypatch, code)
    trip.currency, trip.budget = explicit_budget(raw["request"])
    selection = optimize(
        Finish(trip=trip, candidates=[proposal(raw["selected"])]),
        rows,
        complete=True,
        prompt=raw["request"],
    )["selected"]
    assert not any(g.startswith("Requires confirmation") for g in selection["gaps"])
    if code == "F3":
        assert not selection["issues"]
    elif code == "C2":
        assert trip.budget == 10
        assert "Known costs exceed the trip budget" in selection["issues"]
    else:
        assert selection["issues"] == [
            "Priced items plus requested reserves exceed budget"
        ]


def test_model_phrased_requirements_match_only_the_actual_journey(frozen):
    raw, rows, trip = frozen
    trip.requirements = [
        "Round trip from Seattle (SEA) to San Francisco (SFO)",
        "Include both flights",
        "Include a hotel",
        "Flights between Seattle and San Francisco",
        "Flights from Seattle to San Francisco and return",
        "Flights between Seattle and Los Angeles",
    ]
    result = evaluate(proposal(raw["selected"]), trip, rows, complete=True)
    assert [
        gap for gap in result["gaps"] if gap.startswith("Requires confirmation")
    ] == ["Requires confirmation: flights between seattle and los angeles"]


# One change per trial. Replacement must come from a different retrieved offer.
ERRORS = [
    ("missing outbound", "Missing leg"),
    ("missing return", "Missing leg"),
    ("duplicate ticket leg", "Duplicate flight"),
    ("missing stay", "Lodging does not cover"),
    ("duplicate stay", "Duplicate hotel"),
    ("early checkin", "before hotel check-in"),
    ("late checkout", "after hotel check-out"),
    ("wrong night", "searched stay dates"),
    ("lost access", "Missing airport transfer"),
    ("lost arrival transfer", "Missing airport transfer"),
    ("lost local leg", "Unresolved journey"),
    ("short route", "shorter than the provider"),
    ("overlap", "Overlap"),
    ("closed museum", "outside published"),
    ("short buffer", "Airport buffer too short"),
    ("wrong time zone", "differs from venue"),
]


def test_dated_multi_city_requirement_checks_each_flight():
    from travel.optimize import matches_requirement

    report = load("review-lisbon-madrid.json")
    trip = Trip.model_validate(report["trip"])
    evidence = {k: Evidence.model_validate(v) for k, v in report["evidence"].items()}
    items = report["selected"]["items"]
    request = "three separate flights: stn to lis departing 2027-03-09, lis to mad on 2027-03-12, mad to stn returning 2027-03-15"
    assert matches_requirement(request, items, evidence, trip)
    assert not matches_requirement(
        request.replace("2027-03-12", "2027-03-13"), items, evidence, trip
    )
    assert matches_requirement(
        "car transfers from and to each airport", items, evidence, trip
    )
    assert matches_requirement("research intercity options", items, evidence, trip)


def test_optional_travel_day_visit_can_fit_the_reserves(monkeypatch):
    from travel.journey import without_optional_travel_visits

    recorded, rows, trip = freeze_snapshot(monkeypatch, "F7")
    trip.budget = Decimal(2300)
    original = proposal(recorded["selected"])
    trimmed = without_optional_travel_visits(original, rows, recorded["request"])
    choice = optimize(
        Finish(trip=trip, candidates=[trimmed]),
        rows,
        complete=True,
        prompt=recorded["request"],
    )["selected"]
    assert len(trimmed.items) == len(original.items) - 3
    assert not choice["issues"]
    assert Decimal(choice["planning_subtotal"]) <= trip.budget


@pytest.mark.parametrize(("fault", "expected"), ERRORS, ids=[e[0] for e in ERRORS])
def test_reject_and_replace(frozen, fault, expected):
    raw, rows, trip = frozen
    plan = proposal(raw["selected"])
    assert not evaluate(plan, trip, rows, complete=True)["issues"]
    items = plan.items
    access, outbound, arrival, hotel, local, visit = items[:6]
    remove = {
        "missing outbound": outbound,
        "missing return": items[-2],
        "missing stay": hotel,
        "lost access": access,
        "lost arrival transfer": arrival,
        "lost local leg": local,
    }
    if fault in remove:
        items.remove(remove[fault])
    elif fault == "duplicate ticket leg":
        items.append(outbound)
    elif fault == "duplicate stay":
        items.append(hotel)
    elif fault == "early checkin":
        hotel.start -= timedelta(hours=2)
    elif fault == "late checkout":
        hotel.end = hotel.end.replace(hour=12)
    elif fault == "wrong night":
        hotel.start += timedelta(days=1)
    elif fault == "short route":
        local.end = local.start + timedelta(seconds=10)
    elif fault == "overlap":
        local.end += timedelta(minutes=20)
    elif fault == "closed museum":
        visit.start -= timedelta(hours=3)
        visit.end -= timedelta(hours=3)
    elif fault == "short buffer":
        access.end += timedelta(minutes=20)
    elif fault == "wrong time zone":
        visit.start = visit.start.astimezone(UTC)
    check = evaluate(plan, trip, rows, complete=True)
    assert any(expected in issue for issue in check["issues"])
    alternative = proposal(raw["alternatives"][0])
    result = optimize(
        Finish(trip=trip, candidates=[plan, alternative]),
        rows,
        complete=True,
        prompt=raw["request"],
    )
    assert not result["selected"]["issues"]
    assert result["selected"]["items"] == raw["alternatives"][0]["items"]
    assert result["alternatives"][0]["issues"]


def test_price_freshness_and_location(monkeypatch):
    monkeypatch.setenv("SERPAPI_API_KEY", "example")
    args = Stay(
        city="London",
        center={"latitude": 51.5, "longitude": -0.12},
        check_in="2027-03-15",
        check_out="2027-03-18",
        adults=1,
    )

    def payload(request):
        assert request.url.params["no_cache"] == "true"
        return httpx.Response(
            200,
            json={
                "properties": [
                    {
                        "name": "Wrong country",
                        "gps_coordinates": {"latitude": 30, "longitude": -81},
                        "total_rate": {"extracted_lowest": 1},
                    },
                    {
                        "name": "No total",
                        "gps_coordinates": args.center.model_dump(),
                        "rate_per_night": {"extracted_lowest": 40},
                    },
                    {
                        "name": "Matched",
                        "gps_coordinates": args.center.model_dump(),
                        "total_rate": {
                            "extracted_after_taxes_fees": 250,
                            "extracted_lowest": 225,
                        },
                        "check_in_time": "3:30 PM",
                        "link": "https://example.org",
                    },
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(payload)) as client:
        (row,) = Providers(client).search_hotels(args)
        assert row.name == "Matched" and row.amount == 250
        assert row.details["check_in_information"]["check_in_after_time"] == "15:30:00"
    stale = httpx.MockTransport(
        lambda req: httpx.Response(
            200, json={"search_metadata": {"created_at": "2020-10-10T00:00:00Z"}}
        )
    )
    with (
        httpx.Client(transport=stale) as client,
        pytest.raises(Unavailable, match="expired"),
    ):
        Providers(client).search_hotels(args)


def test_serp_hours_exclude_closed_and_support_midnight():
    hours = {
        "periods": weekly_periods(
            {"monday": "10 AM–1 PM, 3 PM–2 AM", "tuesday": "Closed"}
        )
    }
    start = datetime.fromisoformat("2027-03-02T00:30:00+01:00")
    assert inside_hours(hours, start, start + timedelta(hours=1))
    assert not inside_hours(hours, start, start + timedelta(hours=2))
    assert not inside_hours(
        hours, start + timedelta(hours=10), start + timedelta(hours=11)
    )


def test_missing_airfare_never_enters_reserves(frozen):
    raw, rows, trip = frozen
    plan = proposal(raw["selected"])
    rows[plan.items[1].evidence].amount = None
    result = optimize(
        Finish(trip=trip, candidates=[plan]), rows, complete=True, prompt=raw["request"]
    )["selected"]
    assert result["known_total"] == "251.00" and result["total_status"] == "incomplete"
    assert all("flight" not in r["assumption"] for r in result["reserves"])
    assert "Air journey incomplete" in result["issues"]


def test_locked_ceiling():
    from travel.request import explicit_budget

    assert explicit_budget("Budget USD 10. Allow USD 60 per ride.") == ("USD", 10)
    assert explicit_budget("budget: EUR 1,740.50") == ("EUR", 1740.5)
    assert explicit_budget("Budget USD 200 per day") is None
    assert explicit_budget("Budget USD 2.509") is None


def test_stale_lodging_retracts_both_subtotals(frozen):
    raw, rows, _trip = frozen
    hotel = next(row for row in rows.values() if row.name == "Casa Loma Hotel")
    hotel.retrieved -= timedelta(hours=1)
    fares.discard_expired(raw, rows, raw["trace"])
    choice = raw["selected"]
    assert "planning_subtotal" not in choice and choice["known_total"] == "214.00"
    assert "Hotel price unavailable" in choice["gaps"]
    assert all(i["kind"] != "hotel" for i in choice["items"])


def test_controller_rebuild_from_snapshot(frozen, monkeypatch):
    from travel.agent import Session
    from travel.catalog import Unavailable
    from travel.journey import Journey, Research

    raw, rows, trip = frozen
    queries = {}
    for event in raw["trace"]:
        if event["state"] == "started":
            args = event["inputs"]
        if event["state"] == "returned":
            queries[event["tool"], json.dumps(args, sort_keys=True)] = event["evidence"]

    class Snapshot:
        def forecast(self, args):
            raise Unavailable("Outside window")

        def __getattr__(self, name):
            def respond(args):
                data = args.model_dump(mode="json")
                if name == "visit_hours":
                    data["query"] = data["query"].replace("museums in", "museum in")
                ids = queries.get((name, json.dumps(data, sort_keys=True)), [])
                return [rows[ref].model_copy(deep=True) for ref in ids]

            return respond

    session = Session()
    session.evidence = {ref: r for ref, r in rows.items() if r.kind == "flight"}
    session.next_id = 11
    trace = []

    def emit(name, state, **kwargs):
        trace.append({"tool": name, "state": state, **kwargs})

    monkeypatch.delenv("TRAVEL_MAX_CALLS", raising=False)
    result = Research(session, Snapshot(), emit, trace).assemble(
        trip,
        Journey(activity="museum", priority="time"),
        list(session.evidence),
        raw["request"],
    )
    assert not result["selected"]["issues"]
    assert result["selected"]["known_total"] == "465.00"
    assert result["selected"]["planning_subtotal"] == "1395.00"
    assert len(result["alternatives"]) >= 1
    assert any(event["tool"] == "validate" for event in trace)


def test_rate_limit_reason_omits_account():
    from openai import RateLimitError

    from travel.llm import failure_reason

    response = httpx.Response(
        429,
        headers={"Retry-After": "42"},
        request=httpx.Request("POST", "https://example.com"),
    )
    exc = RateLimitError(
        "tokens per day reached for private-account", response=response, body=None
    )
    message = failure_reason(exc)
    assert "tokens per day" in message and "private" not in message
    assert "42 seconds" in message


def test_quota_error_can_restore_request(monkeypatch):
    from contextlib import contextmanager

    from streamlit.testing.v1 import AppTest

    prompt = "Plan Boston to Lisbon and Madrid for two people."
    requests = []

    @contextmanager
    def quota_stream(method, url, *, json, timeout):
        requests.append(json["prompt"])
        yield httpx.Response(
            200,
            request=httpx.Request(method, url),
            text='{"event":"error","status":429,"message":"Model quota reached."}\n',
        )

    monkeypatch.setattr(httpx, "stream", quota_stream)
    ui = AppTest.from_file(str(ROOT.parent / "app.py"), default_timeout=20).run()
    ui.chat_input[0].set_value(prompt).run()
    assert ui.error and not ui.exception
    restore = next(
        button for button in ui.button if button.label == "Restore trip request"
    )
    restore.click().run()
    assert not ui.exception
    assert ui.chat_input[0].value == prompt
    assert requests == [prompt]
