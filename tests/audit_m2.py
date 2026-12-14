"""Audit saved two-key Streamlit results without any provider or model access."""

import json
import re
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from zoneinfo import ZoneInfo

from travel.geography import distance_km


def clock(value):
    text = "".join(value.upper().split())
    return datetime.strptime(text, "%I:%M%p" if ":" in text else "%I%p").time()


def audit(report, model="openai/gpt-oss-20b"):
    assert "trip" in report, report.get("error", "No trip returned")
    trip = report["trip"]
    data = report["evidence"]
    choice = report["selected"]
    events = choice["items"]
    start, end = date.fromisoformat(trip["start"]), date.fromisoformat(trip["end"])
    assert trip["adults"] == 1 and trip["currency"] == "USD"
    assert trip["budget"] and Decimal(trip["budget"]) == Decimal(
        re.search(r"Budget USD (\d+)", report["request"])[1]
    ), "Explicit budget missing or changed"
    dates = re.findall(r"\d{4}-\d{2}-\d{2}", report["request"])
    assert dates[0] == trip["start"] and dates[-1] == trip["end"]
    assert report["metrics"][0] == "USD " + choice["known_total"]
    assert report["model"] == model and report["api_mode"] == "chat"
    if report["provider"] == "openai":
        assert report["response_model"] == model
    assert set(report["credentials"]) == {"GROQ_API_KEY", "SERPAPI_API_KEY"}
    assert any(e["tool"] == "search_web" and e.get("count") for e in report["trace"])
    assert all(
        any(e.get("actor") == "model" and e["tool"] == tool for e in report["trace"])
        for tool in ("interpret_trip", "search_flights", "assemble_journey")
    )
    stays = []
    flight_codes = []
    priced = {}
    visits = []
    legs = []
    before = []
    after = []
    for event in events:
        ref = event["evidence"]
        row = data[ref]
        details = row["details"]
        assert row["source"] and row["retrieved"]
        a, b = map(datetime.fromisoformat, (event["start"], event["end"]))
        assert start <= a.date() <= b.date() <= end and a < b
        kind = row["kind"]
        if kind == "flight":
            raw = details["provider_response"]
            assert raw["passengers"]["adults"] == 1 and raw["currency"] == "USD"
            priced[ref] = Decimal(str(raw["itinerary"]["price"]))
            assert priced[ref] > 0
            segments = details["slices"][event["slice_index"]]["segments"]
            assert (
                a.isoformat() == segments[0]["departing_at"]
                and b.isoformat() == segments[-1]["arriving_at"]
            )
            for left, right in pairwise(segments):
                assert left["destination"]["iata_code"] == right["origin"]["iata_code"]
                assert datetime.fromisoformat(
                    right["departing_at"]
                ) - datetime.fromisoformat(left["arriving_at"]) >= timedelta(minutes=30)
            src, dst = segments[0]["origin"], segments[-1]["destination"]
            flight_codes.append((src["iata_code"], dst["iata_code"]))
        elif kind == "hotel":
            assert (str(a.date()), str(b.date())) == (
                details["check_in"],
                details["check_out"],
            )
            assert details["adults"] == details["rooms"] == 1
            assert a.time() >= clock(details["check_in_time"]) and b.time() <= clock(
                details["check_out_time"]
            )
            rate = details["total_rate"]
            priced[ref] = Decimal(
                str(rate.get("extracted_after_taxes_fees", rate["extracted_lowest"]))
            )
            assert priced[ref] > 0
            stays.append((a, b, details))
            continue
        elif kind == "place":
            src = dst = details["location"]
            zone = ZoneInfo(details["timeZone"]["id"])
            assert a.utcoffset() == a.astimezone(zone).utcoffset()
            text = details["operating_hours"][a.strftime("%A").lower()]
            windows = [
                span.strip().replace("–", "-").split("-") for span in text.split(",")
            ]
            assert text.lower() == "open 24 hours" or any(
                clock(x) <= a.time() < b.time() <= clock(y) for x, y in windows if y
            )
            visits.append((a, b, src))
        else:
            assert kind == "route"
            src, dst = details["origin"], details["destination"]
            assert (b - a).total_seconds() >= details["seconds"] > 0
        legs.append((a, b, src, dst, kind))
    assert legs[0][4] == legs[-1][4] == "route"
    assert distance_km(legs[0][2], legs[-1][3]) < 0.1
    for left, right in pairwise(legs):
        assert left[1] <= right[0] and distance_km(left[3], right[2]) < 0.1
        minutes = (right[0] - left[1]).total_seconds() / 60
        if right[4] == "flight":
            assert left[4] == "route" and minutes >= 90
            before.append(minutes)
        if left[4] == "flight":
            assert right[4] == "route" and minutes >= 60
            after.append(minutes)
    assert len(flight_codes) == len(stays) + 1 == len(trip["destinations"]) + 1
    assert flight_codes[0][0] == flight_codes[-1][1]
    assert stays[0][0].date() == start and stays[-1][1].date() == end
    assert all(x[1].date() == y[0].date() for x, y in pairwise(stays))
    counts = {}
    for city, (checkin, checkout, hotel) in zip(trip["destinations"], stays):
        assert city == hotel["city"].split(",")[0]
        assert distance_km(hotel["gps_coordinates"], hotel["center"]) <= 12
        counts[city] = sum(
            checkin <= a < b <= checkout and distance_km(hotel["center"], p) < 12
            for a, b, p in visits
        )
        assert counts[city] > 0, f"No scheduled visit in {city}"
        assert any(
            b <= checkin and distance_km(dst, hotel["gps_coordinates"]) < 0.1
            for a, b, src, dst, k in legs
            if k == "route"
        )
        assert any(
            a >= checkout and distance_km(src, hotel["gps_coordinates"]) < 0.1
            for a, b, src, dst, k in legs
            if k == "route"
        )
    assert sum(counts.values()) == len(visits)
    for offset in range(1, (end - start).days):
        assert any(
            a.date() == start + timedelta(days=offset) and k in {"place", "flight"}
            for a, b, src, dst, k in legs
        )
    ledger = choice["costs"]
    assert Counter(c["evidence"] for c in ledger) == Counter(priced.keys())
    assert all(
        Decimal(c["converted_party_cost"]) == priced[c["evidence"]] for c in ledger
    )
    known = sum(priced.values())
    assert known == Decimal(choice["known_total"])
    rides = sum(leg[4] == "route" for leg in legs)
    reserves = 65 * ((end - start).days + 1) + 55 * rides + 40 * len(visits) + 150
    assert known + reserves == Decimal(choice["planning_subtotal"])
    assert (known > Decimal(trip["budget"])) == any(
        "Known costs exceed" in x for x in choice["issues"]
    )
    return {
        "route": flight_codes,
        "visits": counts,
        "drives": rides,
        "nights": (end - start).days,
        "min_preflight": min(before),
        "min_postflight": min(after),
        "published_USD": str(known),
        "reserves_USD": reserves,
        "planning_USD": choice["planning_subtotal"],
    }


if __name__ == "__main__":
    for path in sorted(Path("evidence/evaluation").glob("??.json")) + [
        Path("evidence/review-lisbon-madrid.json")
    ]:
        result = json.loads(path.read_text(encoding="utf8"))
        try:
            print(path.stem, audit(result), result["selected"]["issues"])
        except (AssertionError, KeyError, ValueError, TypeError) as exc:
            print(
                path.stem,
                str(exc) or "Independent check failed",
                result.get("selected", {}).get("issues"),
            )
