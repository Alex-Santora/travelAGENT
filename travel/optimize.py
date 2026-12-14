import itertools
import re
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal

from .fares import current_fare, model_fare_claim
from .geography import distance_km
from .request import explicit_flight_legs
from .schedule import airport_buffer, checked_times


def endpoints(row, slot):
    d = row.details
    if row.kind == "flight":
        segs = d["slices"][slot.slice_index]["segments"]
        return segs[0]["origin"], segs[-1]["destination"]
    if row.kind == "route":
        return d.get("origin"), d.get("destination")
    loc = d.get("location") or d.get("gps_coordinates") or {}
    point = loc.get("geographic_coordinates", loc)
    return point, point


def sourced_web_visit(row, slot):
    excerpt = (
        row.name
        + " "
        + str(row.details.get("snippet") or row.details.get("research_summary") or "")
    )
    return bool(
        slot.web_activity
        and slot.web_activity.casefold() in excerpt.casefold()
        and slot.end.timestamp() - slot.start.timestamp() <= 12 * 3600
    )


def city_label(value):
    return re.sub(r"\s+d\.?c\.?$", "", value.casefold().split(",")[0].strip())


def matches_flight_route(term, events, evidence, trip):
    prefix = re.match(r"(?:round[ -]trip(?: flights?)?|flights?)(?:\s+|$)", term)
    if not prefix:
        return None
    requested = term[prefix.end() :]
    requested, returns = re.subn(r"\s+and (?:return(?: flight)?|back)$", "", requested)
    round_trip = prefix[0].startswith("round") or bool(returns)
    between = re.fullmatch(r"between (.+) and (.+)", requested)
    pair = between or re.fullmatch(r"(?:from )?(.+) to (.+)", requested)
    if requested and not pair:
        return None

    def airport_matches(name, airport):
        code = re.search(r"\(([a-z]{3})\)$", name)
        if code:
            return airport["iata_code"].casefold() == code[1]
        return airport["iata_code"].casefold() == name or any(
            row.kind == "location"
            and city_label(row.name) == city_label(name)
            and distance_km(row.details, airport) <= 100
            for row in evidence.values()
        )

    flown = []
    for event in events:
        if event["kind"] == "flight":
            segments = evidence[event["evidence"]].details["slices"][
                event["slice_index"]
            ]["segments"]
            flown.append((segments[0]["origin"], segments[-1]["destination"]))
    if not pair:
        return len(flown) == len(trip.destinations) + 1 and (
            not round_trip or flown[0][0]["iata_code"] == flown[-1][1]["iata_code"]
        )
    source, destination = pair.groups()
    outbound = any(
        airport_matches(source, a) and airport_matches(destination, b) for a, b in flown
    )
    inbound = any(
        airport_matches(destination, a) and airport_matches(source, b) for a, b in flown
    )
    return (
        outbound and inbound if round_trip else outbound or (bool(between) and inbound)
    )


def matches_requirement(term, events, evidence, trip):
    """Check common transport and sightseeing constraints against actual events."""
    term = re.sub(r"^(?:include|provide|arrange)\s+(?:an?\s+)?", "", term)
    routes = [evidence[i["evidence"]] for i in events if i["kind"] == "route"]
    visits = [i for i in events if i["kind"] == "place"]
    if "flight" in term and (requested_legs := explicit_flight_legs(term)):
        scheduled = set()
        for event in events:
            if event["kind"] == "flight":
                segments = evidence[event["evidence"]].details["slices"][
                    event["slice_index"]
                ]["segments"]
                scheduled.add(
                    (
                        segments[0]["origin"]["iata_code"],
                        segments[-1]["destination"]["iata_code"],
                        date.fromisoformat(event["start"][:10]),
                    )
                )
        return requested_legs <= scheduled
    if re.fullmatch(r"research intercity (?:options|transport|transportation)", term):
        return (
            all(
                any(
                    row.kind == "web"
                    and f"from {a} to {b}".casefold()
                    in row.details.get("query", "").casefold()
                    for row in evidence.values()
                )
                for a, b in itertools.pairwise(trip.destinations)
            )
            and len(trip.destinations) > 1
        )
    flight = matches_flight_route(term, events, evidence, trip)
    if flight is not None:
        return flight
    if term.startswith("hotel in "):
        name = city_label(term.removeprefix("hotel in "))
        return any(
            i["kind"] == "hotel"
            and city_label(evidence[i["evidence"]].details.get("city", "")) == name
            for i in events
        )
    if term in {"both flights", "outbound and return flights"}:
        return sum(i["kind"] == "flight" for i in events) == len(trip.destinations) + 1
    if term in {"hotel", "hotels", "accommodation", "lodging"}:
        return sum(i["kind"] == "hotel" for i in events) == len(trip.destinations)
    if term in {
        "car transfers",
        "car transfer",
        "car transfers from and to each airport",
        "car transfers to and from each airport",
        "car",
        "airport transfer",
        "transfers",
        "airport access at both ends",
        "city center airport access at both ends",
        "local transport",
        "local transportation",
        "airport transfers",
        "city center airport access",
        "airport access",
    }:
        return len([r for r in routes if "airport" in r.name.casefold()]) >= 2 * (
            1 + len(trip.destinations)
        ) and all(r.details.get("mode") == "DRIVE" for r in routes)
    if term in {
        "museums",
        "museum",
        "museum visits",
        "daily museum sightseeing where time permits",
        "museum sightseeing",
        "daily museum sightseeing",
        "daily museum visits",
        "daily sightseeing",
        "sightseeing",
    }:
        dates = {
            i["start"][:10]
            for i in visits
            if "museum" not in term
            or "museum"
            in (
                i["name"] + " " + str(evidence[i["evidence"]].details.get("type", ""))
            ).casefold()
        }
        if "daily" in term:
            flights = {i["start"][:10] for i in events if i["kind"] == "flight"}
            return bool(dates) and all(
                str(trip.start + timedelta(days=d)) in dates | flights
                for d in range((trip.end - trip.start).days + 1)
            )
        return bool(dates)
    return None


def evaluate(candidate, trip, evidence, complete=False):
    issues, gaps = [], [gap for gap in candidate.gaps if not model_fare_claim(gap)]
    events, intervals, stays, prices = [], [], [], []
    seen_flights, billed_hotels = set(), set()
    flight_slices = {}
    for slot in candidate.items:
        flight_slices.setdefault(slot.evidence, set()).add(slot.slice_index)
    rates = {
        (r.details["base"], r.details["target"]): r
        for r in evidence.values()
        if r.kind == "fx"
    }
    total = Decimal(0)
    required = {r.casefold(): False for r in trip.requirements}
    kinds = Counter()
    minutes = 0
    positions = []
    transfers = 0
    for slot in candidate.items:
        row = evidence.get(slot.evidence)
        if not row or row.kind in ("fx", "location", "airport", "weather"):
            raise ValueError("Use schedulable evidence IDs from this conversation.")
        if row.kind == "flight" and not current_fare(row, trip.adults):
            gaps.append("Flight price unavailable")
            if row.details.get("adults") != trip.adults:
                issues.append(f"{row.name} has different occupancy")
            continue
        if (
            row.kind == "place"
            and not row.details.get("timeZone")
            and row.details.get("location")
        ):
            point = row.details["location"]
            zones = [
                (distance_km(point, r.details), r.details["timezone"])
                for r in evidence.values()
                if r.kind == "location"
                and r.details.get("timezone")
                and r.details.get("latitude") is not None
            ]
            if zones and min(zones)[0] <= 10:
                row = row.model_copy(
                    update={
                        "details": row.details | {"timeZone": {"id": min(zones)[1]}}
                    }
                )
        if row.kind == "web":
            if not sourced_web_visit(row, slot):
                gaps.append(
                    "Research source awaiting a scheduled venue or service: " + row.name
                )
                continue
            row = row.model_copy(update={"name": slot.web_activity})
        start, end, problems = checked_times(slot, row)
        issues.extend(f"{row.name}: {p}" for p in problems)
        if start.date() < trip.start or end.date() > trip.end:
            issues.append(f"{row.name} falls outside the trip dates")
        kinds[row.kind] += 1
        data = row.details
        first, last = endpoints(row, slot)
        if row.kind == "hotel":
            positions.extend(
                [
                    (start.timestamp(), start.timestamp(), row.name, first, last),
                    (end.timestamp(), end.timestamp(), row.name, first, last),
                ]
            )
        else:
            positions.append(
                (start.timestamp(), end.timestamp(), row.name, first, last)
            )
        if row.kind == "flight":
            transfers += len(data["slices"][slot.slice_index]["segments"]) - 1
        if row.kind == "route":
            transfers += max(0, len(data.get("transit", [])) - 1)
        if row.kind == "place" and not data.get("regularOpeningHours", {}).get(
            "periods"
        ):
            gaps.append("Operating hours unverified: " + row.name)
        if row.kind in ("hotel", "flight") and data.get("adults") != trip.adults:
            issues.append(f"{row.name} has different occupancy")
        if row.kind == "hotel":
            if (str(start.date()), str(end.date())) != (
                data["check_in"],
                data["check_out"],
            ):
                issues.append(f"{row.name} does not match searched stay dates")
            if slot.evidence in billed_hotels:
                issues.append("Duplicate hotel stay")
            billed_hotels.add(slot.evidence)
            stays.append((start.date(), end.date()))
        else:
            intervals.append((start.timestamp(), end.timestamp(), row.kind, row.name))
        if row.kind in ("flight", "route"):
            minutes += (end.timestamp() - start.timestamp()) / 60
        event = {
            "evidence": slot.evidence,
            "name": row.name,
            "kind": row.kind,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "timing": "provider" if row.kind == "flight" else "proposed",
        }
        events.append(event)
        for term in required:
            if (
                term in row.name.casefold()
                or term in str(data.get("displayName", "")).casefold()
            ):
                required[term] = True
        if row.kind == "flight":
            event["slice_index"] = slot.slice_index
            if flight_slices[slot.evidence] != set(range(len(data["slices"]))):
                gaps.append("Flight price unavailable")
                issues.append("Missing leg of selected flight offer")
                continue
            if data.get("ticket") == "separate":
                gaps.append(
                    "Combined itinerary fare unavailable. Separate tickets only."
                )
            if (slot.evidence, slot.slice_index) in seen_flights:
                issues.append("Duplicate flight slice")
            billed = any(i == slot.evidence for i, _ in seen_flights)
            seen_flights.add((slot.evidence, slot.slice_index))
            if billed:
                continue
        if row.amount is None:
            gaps.append(f"Unpriced: {row.name}")
            continue
        amount = row.amount * (trip.adults if row.basis == "per traveler" else 1)
        conversion = None
        if row.currency != trip.currency:
            conversion = rates.get((row.currency, trip.currency))
            if not conversion:
                gaps.append(
                    f"Missing {row.currency}/{trip.currency} rate for {row.name}"
                )
                continue
            amount *= Decimal(str(conversion.details["rate"]))
        amount = amount.quantize(Decimal(".01"))
        total += amount
        prices.append(
            {
                "evidence": slot.evidence,
                "item": row.name,
                "amount": str(row.amount),
                "currency": row.currency,
                "basis": row.basis,
                "status": row.price_status,
                "converted_party_cost": str(amount),
                "exchange_source": conversion.source if conversion else None,
            }
        )
    tickets = {ref for ref, _ in seen_flights}
    if len(tickets) > 1:
        gaps.append("Combined itinerary fare unavailable. Separate tickets only.")
    if any(
        evidence[ref].details.get("requested_legs", 0) > len(tickets) for ref in tickets
    ):
        gaps.append("Flight price unavailable for one or more legs.")
    for pause in candidate.breaks:
        if (
            pause.end <= pause.start
            or pause.start.date() < trip.start
            or pause.end.date() > trip.end
        ):
            issues.append("Break falls outside valid trip hours")
        intervals.append(
            (pause.start.timestamp(), pause.end.timestamp(), "break", pause.kind)
        )
        events.append(
            {
                "evidence": None,
                "name": pause.kind.title(),
                "kind": "break",
                "start": pause.start.isoformat(),
                "end": pause.end.isoformat(),
                "timing": "proposed",
            }
        )
    positions.sort(key=lambda p: (p[0], p[1]))
    for left, right in itertools.pairwise(positions):
        a, b = left[4], right[3]
        if (
            a
            and b
            and all(
                point.get(k) is not None
                for point in (a, b)
                for k in ("latitude", "longitude")
            )
        ) and distance_km(a, b) > 0.5:
            gaps.append(f"Missing connecting leg between {left[2]} and {right[2]}")
    intervals.sort()
    for last, nxt in itertools.pairwise(intervals):
        if nxt[0] < last[1]:
            issues.append(f"Overlap: {last[3]} and {nxt[3]}")
        elif "flight" in (last[2], nxt[2]) and nxt[0] - last[1] < 3600:
            issues.append(f"Less than one hour for airport procedures near {nxt[3]}")
        elif (
            all(k not in ("flight", "route", "break") for k in (last[2], nxt[2]))
            and last[3] != nxt[3]
        ):
            gaps.append(f"Travel time unverified between {last[3]} and {nxt[3]}")
    stays.sort()
    if any(nxt[0] < last[1] for last, nxt in itertools.pairwise(stays)):
        issues.append("Overlapping hotel reservations")
    for term, matched in required.items():
        if complete:
            check = matches_requirement(term, events, evidence, trip)
            if check is not None:
                matched = check
        if not matched:
            gaps.append("Requires confirmation: " + term)
    covered_days = {
        event["start"][:10]
        for event in events
        if event["kind"] not in ("hotel", "break")
    }
    missing_days = (trip.end - trip.start).days + 1 - len(covered_days)
    if missing_days > 0:
        gaps.append(f"{missing_days} trip day(s) have no sourced visit or journey")
    covered_nights = set()
    for arrival, departure in stays:
        for i in range(min((departure - arrival).days, 366)):
            covered_nights.add(arrival + timedelta(days=i))
    if stays and len(covered_nights) < (trip.end - trip.start).days:
        gaps.append(
            "Some nights have no confirmed accommodation or overnight transport"
        )
    if trip.end > trip.start and not stays:
        gaps.append("No dated accommodation selected")
    if not kinds["route"]:
        gaps.append("Local transfers and travel times unverified")
    if len(trip.destinations) > 1 and not kinds["route"] and not kinds["flight"]:
        gaps.append("Intercity transportation missing")
    anchors = {}
    for city in trip.destinations:
        matches = [
            r
            for r in evidence.values()
            if r.kind == "location"
            and r.name.casefold() == city.split(",")[0].strip().casefold()
        ]
        visited = [
            p
            for leg in positions
            for p in leg[3:5]
            if p and p.get("latitude") is not None and p.get("longitude") is not None
        ]
        known = [
            r for r in matches if any(distance_km(r.details, p) < 60 for p in visited)
        ]
        if not known:
            gaps.append("No geographically verified itinerary stop in " + city)
        else:
            anchors[city] = known[0].details
    for src, dst in itertools.pairwise(trip.destinations):
        if src not in anchors or dst not in anchors:
            gaps.append(f"Transport unverified between {src} and {dst}")
            continue
        linked = False
        for slot in candidate.items:
            row = evidence[slot.evidence]
            if row.kind not in ("flight", "route"):
                continue
            a, b = endpoints(row, slot)
            if all(
                p and p.get("latitude") is not None and p.get("longitude") is not None
                for p in (a, b)
            ) and (
                distance_km(a, anchors[src]) < 60 and distance_km(b, anchors[dst]) < 60
            ):
                linked = True
                break
        if not linked:
            gaps.append(f"No routed or quoted journey from {src} to {dst}")
    if complete:
        ordered = sorted(
            events, key=lambda e: datetime.fromisoformat(e["start"]).timestamp()
        )

        def connected(flight, route, arrival):
            if route["kind"] != "route":
                return False
            flight_row = evidence[flight["evidence"]]
            leg = flight_row.details["slices"][flight["slice_index"]]["segments"]
            airport = leg[-1]["destination"] if arrival else leg[0]["origin"]
            endpoint = evidence[route["evidence"]].details.get(
                "origin" if arrival else "destination"
            )
            return bool(endpoint and distance_km(airport, endpoint) < 0.5)

        for i, event in enumerate(ordered):
            if event["kind"] == "flight" and (
                not i
                or i + 1 == len(ordered)
                or not connected(event, ordered[i - 1], False)
                or not connected(event, ordered[i + 1], True)
            ):
                issues.append("Missing airport transfer near " + event["name"])
        for i, (_, _, kind, name) in enumerate(intervals):
            if kind != "flight":
                continue
            if (
                i == 0
                or i + 1 == len(intervals)
                or intervals[i - 1][2] != "route"
                or intervals[i + 1][2] != "route"
            ):
                issues.append("Missing airport transfer near " + name)
            elif (
                intervals[i][0] - intervals[i - 1][1] < airport_buffer().total_seconds()
                or intervals[i + 1][0] - intervals[i][1]
                < airport_buffer(arrival=True).total_seconds()
            ):
                issues.append("Airport buffer too short near " + name)
        if kinds["flight"] != len(trip.destinations) + 1:
            issues.append("Air journey incomplete")
        if len(covered_nights) != (trip.end - trip.start).days or any(
            trip.start + timedelta(days=i) not in covered_nights
            for i in range((trip.end - trip.start).days)
        ):
            issues.append("Lodging does not cover every night")
        for city in trip.destinations:
            if city not in anchors or not any(
                e["kind"] == "place"
                and distance_km(
                    anchors[city], evidence[e["evidence"]].details["location"]
                )
                < 40
                for e in events
            ):
                issues.append("No timed activity in " + city)
        for day in range(1, (trip.end - trip.start).days):
            stamp = str(trip.start + timedelta(days=day))
            if not any(
                e["kind"] in {"flight", "place"} and e["start"][:10] == stamp
                for e in events
            ):
                gaps.append("No activity scheduled on " + stamp)
        if any(
            g.startswith(
                (
                    "Missing connecting",
                    "Operating hours",
                    "Requires confirmation",
                    "No routed",
                )
            )
            for g in gaps
        ):
            issues.append("Unresolved journey, opening hours or required activity")
    if complete and any(
        not evidence[e["evidence"]].source for e in events if e["evidence"]
    ):
        issues.append("Missing source for a scheduled item")
    if not events:
        gaps.append("No sourced schedule items")
    if trip.budget and total > trip.budget:
        issues.append("Known costs exceed the trip budget")
    return {
        "items": sorted(
            events, key=lambda e: datetime.fromisoformat(e["start"]).timestamp()
        ),
        "costs": prices,
        "known_total": str(total.quantize(Decimal(".01"))) if prices else None,
        "currency": trip.currency,
        "total_status": "incomplete"
        if any(
            g.startswith(
                ("Flight price unavailable", "Combined itinerary fare unavailable")
            )
            for g in gaps
        )
        else "partial",
        "travel_minutes": round(minutes),
        "transfers": transfers,
        "geographically_supported_destinations": list(anchors),
        "issues": list(dict.fromkeys(issues)),
        "gaps": list(dict.fromkeys(gaps)),
    }


def optimize(finish, evidence, complete=False, prompt=""):
    choices = [evaluate(c, finish.trip, evidence, complete) for c in finish.candidates]

    if prompt:
        from .budget import audit_budget

        for choice in choices:
            audit_budget(choice, finish.trip.model_dump(mode="json"), prompt, evidence)

    def subtotal(c):
        return Decimal(c.get("planning_subtotal") or c["known_total"])

    totals = [subtotal(c) for c in choices if c["known_total"] is not None]
    times = [c["travel_minutes"] for c in choices]

    def normalized(value, values):
        if not values or max(values) == min(values):
            return Decimal(0)
        return Decimal(value - min(values)) / Decimal(max(values) - min(values))

    def score(c):
        cost = subtotal(c) if c["known_total"] is not None else Decimal("Infinity")
        if finish.priority == "balanced":
            combined = (
                normalized(cost, totals) if cost.is_finite() else Decimal(1)
            ) + normalized(c["travel_minutes"], times)
            effort = (combined, c["transfers"], cost)
        elif finish.priority == "time":
            effort = (c["travel_minutes"], c["transfers"], cost)
        else:
            effort = (cost, c["travel_minutes"], c["transfers"])
        gaps = sum(not (complete and g.startswith("Unpriced:")) for g in c["gaps"])
        return (len(c["issues"]), gaps, *effort)

    choices.sort(key=score)
    trip = finish.trip.model_dump(mode="json")
    trip["assumptions"] = [a for a in trip["assumptions"] if not model_fare_claim(a)]
    if (
        finish.trip.open_destination
        and choices[0]["geographically_supported_destinations"]
    ):
        trip["destinations"] = choices[0]["geographically_supported_destinations"]
    return {
        "trip": trip,
        "selected": choices[0],
        "alternatives": choices[1:],
    }
