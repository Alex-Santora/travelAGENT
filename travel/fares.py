"""Airfare checks shared by tool dispatch and the cost ledger."""

import re
from datetime import UTC, datetime
from decimal import Decimal

from .schedule import airport_time


def model_fare_claim(text):
    """Only provider evidence and ledger checks may assert airfare or its absence."""
    return bool(
        re.search(r"\b(?:airfares?|flights?|airline tickets?)\b", text, re.IGNORECASE)
        and re.search(
            r"\b(?:airfares?|prices?|priced|pricing|quotes?|costs?|fares?|unpriced|unavailable)\b|[$€£]|\b[A-Z]{3}\s*\d",
            text,
            re.IGNORECASE,
        )
    )


def current_fare(row, adults):
    now = datetime.now(UTC)
    if (
        row.kind != "flight"
        or row.provider
        not in {"Kiwi.com", "Google Flights via SerpApi", "Duffel Flights"}
        or row.price_status not in {"published", "live quote"}
        or row.amount is None
        or row.amount <= 0
        or not row.currency
        or row.basis not in {"party total", "per traveler"}
        or row.details.get("adults") != adults
        or not 0 <= (now - row.retrieved).total_seconds() < 300
    ):
        return False
    try:
        if (expiry := row.details.get("expires_at")) and datetime.fromisoformat(
            expiry
        ) <= now:
            return False
        if created := row.details.get("search_created_at"):
            stamp = datetime.fromisoformat(created.replace(" UTC", "+00:00"))
            if not 0 <= (now - stamp).total_seconds() < 300:
                return False
        first = row.details["slices"][0]["segments"][0]
        return airport_time(first, "departing_at", "origin") > now
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return False


def matches_search(row, request):
    if not current_fare(row, request.adults):
        return False
    actual = []
    for leg in row.details["slices"]:
        first, last = leg["segments"][0], leg["segments"][-1]
        actual.append(
            (
                first["origin"]["iata_code"],
                last["destination"]["iata_code"],
                airport_time(first, "departing_at", "origin").date(),
            )
        )
    expected = [(s.origin, s.destination, s.departure_date) for s in request.slices]
    if row.details.get("ticket") == "separate":
        return len(actual) == 1 and actual[0] in expected
    return actual == expected


def discard_expired(result, evidence, trace):
    """Recheck after model revisions, which can outlast an earlier proposal."""
    expired = {
        ref
        for ref, row in evidence.items()
        if row.kind == "flight" and not current_fare(row, result["trip"]["adults"])
    }
    if not expired:
        return
    for ref in expired:
        del evidence[ref]
    for event in trace:
        if "fares" in event:
            event["fares"] = {
                k: v for k, v in event["fares"].items() if k not in expired
            }
    for schedule in [result["selected"], *result["alternatives"]]:
        if not any(i["evidence"] in expired for i in schedule["items"]):
            continue
        for field in ("items", "costs"):
            schedule[field] = [
                i for i in schedule[field] if i["evidence"] not in expired
            ]
        costs = schedule["costs"]
        total = sum(Decimal(c["converted_party_cost"]) for c in costs)
        schedule["known_total"] = f"{total:.2f}" if costs else None
        schedule["total_status"] = "incomplete"
        schedule["gaps"].append("Flight price unavailable")
        schedule["issues"].append(
            "Flight expired during planning. Refresh the schedule and budget."
        )
        if (
            not costs
            or not result["trip"]["budget"]
            or total <= Decimal(result["trip"]["budget"])
        ):
            schedule["issues"] = [
                s
                for s in schedule["issues"]
                if s != "Known costs exceed the trip budget"
            ]
