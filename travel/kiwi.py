"""Keyless, read-only Kiwi.com MCP flight search. Never synthesize a through fare."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import urlsplit

import httpx

from .models import Evidence
from .serp_flights import normalize_leg

ENDPOINT = "https://mcp.kiwi.com"


def search(http, legs, adults):
    first = legs[0]
    args = {
        "flyFrom": first.origin,
        "flyTo": first.destination,
        "departureDate": first.departure_date.strftime("%d/%m/%Y"),
        "adults": adults,
        "currency": "USD",
    }
    if len(legs) == 2:
        args["returnDate"] = legs[1].departure_date.strftime("%d/%m/%Y")
    response = http.post(
        ENDPOINT,
        headers={
            "Accept": "application/json, text/event-stream",
            "User-Agent": "travelAGENT/2.0",
            "Cache-Control": "no-cache",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "search-flight", "arguments": args},
        },
    )
    response.raise_for_status()
    if int(response.headers.get("age", 0)) > 0:
        return []
    if "text/event-stream" in response.headers.get("content-type", ""):
        messages = (
            json.loads(line[5:])
            for line in response.iter_lines()
            if line.startswith("data:")
        )
        reply = next((m for m in messages if m.get("id") == 1), {})
    else:
        reply = response.json()
    result = reply["result"]
    if result.get("isError"):
        return []
    data = result["structuredContent"]
    if (
        reply.get("id") != 1
        or data.get("error")
        or data["passengers"] != {"adults": adults, "children": 0, "infants": 0}
        or data["currency"] != args["currency"]
    ):
        return []
    offers = []
    for item in data["itineraries"]:
        try:
            offer = normalize_offer(item, legs, adults, data["currency"])
        except (
            KeyError,
            ValueError,
            TypeError,
            IndexError,
            AttributeError,
            ArithmeticError,
        ):
            continue
        # Preserve selected MCP fields verbatim for auditing without raw HTTP bodies.
        offer.details["provider_response"] = {
            "passengers": data["passengers"],
            "currency": data["currency"],
            "resultsCount": data.get("resultsCount"),
            "itinerary": {
                "price": item["price"],
                "priceFormatted": item["priceFormatted"],
                "tripType": item["tripType"],
                **{
                    direction: {
                        key: item[direction][key]
                        for key in ("from", "to", "departureTime", "arrivalTime")
                    }
                    for direction in ("outbound", "inbound")
                    if item.get(direction)
                },
            },
        }
        offers.append(offer)
    ordered = sorted(offers, key=lambda r: r.amount)
    # Preserve low fares plus a daytime choice with room for ground transfers.
    if not ordered:
        return []
    daytime = min(ordered, key=lambda row: convenience(row, legs[-1].departure_date))
    return ordered[:4] + ([daytime] if daytime not in ordered[:4] else [])


def convenience(row, day):
    legs = row.details["slices"]
    start = datetime.fromisoformat(legs[0]["segments"][0]["departing_at"])
    end = datetime.fromisoformat(legs[-1]["segments"][-1]["arriving_at"])
    return (
        end.date() != day,
        end.hour >= 20,
        start.hour < 5,
        sum(len(s["segments"]) for s in legs),
        row.amount,
    )


def normalize_offer(item, legs, adults, currency):
    url = urlsplit(item["bookingUrl"])
    price = item["price"]
    formatted, code = item["priceFormatted"].split()
    if (
        url.scheme != "https"
        or url.netloc not in {"kiwi.com", "www.kiwi.com"}
        or not url.path.strip("/")
        or type(price) not in (int, float)
        or not 0 < price < float("inf")
        or code != currency
        or Decimal(formatted.replace(",", "")) != Decimal(str(price))
        or item["tripType"] != ("return" if len(legs) == 2 else "oneway")
        or bool(item.get("inbound")) != (len(legs) == 2)
    ):
        raise ValueError("Invalid fare")
    slices = []
    previous = 0
    for leg, direction in zip(legs, ("outbound", "inbound")):
        raw = item[direction]
        segments = raw["segments"]
        if (
            (raw["from"], raw["to"]) != (leg.origin, leg.destination)
            or (
                raw["departureTime"] != segments[0]["departureTime"]
                or raw["arrivalTime"] != segments[-1]["arrivalTime"]
            )
            or (
                segments[0]["from"],
                segments[-1]["to"],
                segments[0]["departureTime"][:10],
            )
            != (leg.origin, leg.destination, str(leg.departure_date))
        ):
            raise ValueError("Route or date mismatch")
        flights = []
        for s in segments:
            if not s["carrierName"] or not s["flightNumber"]:
                raise ValueError("Missing carrier or flight number")
            flights.append(
                {
                    "departure_airport": {"id": s["from"], "time": s["departureTime"]},
                    "arrival_airport": {"id": s["to"], "time": s["arrivalTime"]},
                    "airline": s["carrierName"],
                    "flight_number": s["flightNumber"],
                    "duration": s["durationSeconds"] / 60,
                }
            )
        normalized = normalize_leg(
            {"flights": flights, "total_duration": raw["durationSeconds"] / 60}
        )
        for seg in normalized["segments"]:
            start = datetime.fromisoformat(seg["departing_at"]).timestamp()
            end = datetime.fromisoformat(seg["arriving_at"]).timestamp()
            if start < previous or end - start != seg["duration_minutes"] * 60:
                raise ValueError("Flight timing mismatch")
            previous = end
        slices.append(normalized)
    route = " / ".join(f"{leg.origin}–{leg.destination}" for leg in legs)
    return Evidence(
        kind="flight",
        name=f"{slices[0]['segments'][0]['airline']} · {route}",
        provider="Kiwi.com",
        source=item["bookingUrl"],
        retrieved=datetime.now(UTC),
        amount=Decimal(str(price)),
        currency=currency,
        basis="party total",
        price_status="published",
        availability="Confirm price and availability with the seller.",
        details={"slices": slices, "adults": adults, "ticket": item["tripType"]},
    )


def flight_offers(http, request):
    legs = request.slices
    first, last = legs[0], legs[-1]
    if len(legs) == 1 or (
        len(legs) == 2
        and first.origin == last.destination
        and first.destination == last.origin
    ):
        offers = search(http, legs, request.adults)
        if offers or len(legs) == 1:
            return offers

    separate = []
    for leg in legs:
        try:
            rows = search(http, [leg], request.adults)
        except (
            httpx.HTTPError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            IndexError,
        ):
            continue
        if rows:
            best = min(rows, key=lambda row: convenience(row, leg.departure_date))
            best.details["ticket"] = "separate"
            best.details["requested_legs"] = len(legs)
            separate.append(best)
    return separate
