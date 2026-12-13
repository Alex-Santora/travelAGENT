"""Bounded door-to-door search for air trips with one or two city stays."""

import os
from datetime import datetime, time, timedelta
from itertools import pairwise, product
from math import ceil
from typing import Literal
from zoneinfo import ZoneInfo

from .catalog import Unavailable
from .fares import current_fare
from .geography import distance_km
from .models import (
    FX,
    Candidate,
    Finish,
    Model,
    PlacesQuery,
    Query,
    Route,
    Slot,
    Stay,
    Text,
    Weather,
)
from .optimize import endpoints, optimize
from .schedule import airport_buffer, airport_time, inside_hours
from .serp_flights import airport_data


class Journey(Model):
    activity: Text
    priority: Literal["cost", "time", "balanced"] = "balanced"


def point(data):
    return {k: data[k] for k in ("latitude", "longitude")}


def city_name(name):
    raw = name.split(",")[0].split("(")[0].strip()
    airport = airport_data().get(raw.upper()) if len(raw) == 3 else None
    return airport["city"] if airport else raw


def tickets(evidence, trip):
    """Only combine separate offers from a single search, with distinct endpoints."""
    separate = []
    for ref, row in evidence.items():
        if not current_fare(row, trip.adults):
            continue
        slots = []
        for i, leg in enumerate(row.details["slices"]):
            segments = leg["segments"]
            slots.append(
                Slot(
                    evidence=ref,
                    slice_index=i,
                    start=airport_time(segments[0], "departing_at", "origin"),
                    end=airport_time(segments[-1], "arriving_at", "destination"),
                )
            )
        if row.details.get("ticket") == "separate":
            separate.extend(slots)
        else:
            yield slots
    if separate:
        yield sorted(separate, key=lambda s: s.start.timestamp())


class Research:
    def __init__(self, session, providers, progress, trace):
        self.session = session
        self.providers = providers
        self.progress = progress
        self.trace = trace
        self.rows = session.evidence
        self.attempted = {}

    def lookup(self, name, args):
        signature = name + " " + args.model_dump_json()
        if signature in self.attempted:
            return self.attempted[signature]
        ids = self.attempted[signature] = []
        if sum(e["state"] == "started" for e in self.trace) >= int(
            os.getenv("TRAVEL_MAX_CALLS", "36")
        ):
            self.progress(name, "unavailable", message="Research limit reached.")
            return ids
        self.progress(
            name, "started", actor="controller", inputs=args.model_dump(mode="json")
        )
        try:
            rows = getattr(self.providers, name)(args)
            for row in rows:
                ref = f"E{self.session.next_id}"
                self.session.next_id += 1
                self.rows[ref] = row
                ids.append(ref)
            self.progress(name, "returned", count=len(ids), evidence=ids.copy())
        except (ValueError, LookupError, TypeError, ArithmeticError) as exc:
            self.progress(
                name,
                "unavailable",
                message=str(exc)
                if isinstance(exc, Unavailable)
                else "Unreadable response.",
            )
        return ids

    def resolve(self, name, airport):
        refs = self.lookup("resolve_location", Query(query=city_name(name)))
        nearby = [
            self.rows[r]
            for r in refs
            if self.rows[r].details.get("timezone")
            and distance_km(self.rows[r].details, airport) <= 100
        ]
        if not nearby:
            raise Unavailable(f"No resolved city near the selected airport for {name}.")
        return min(nearby, key=lambda r: distance_km(r.details, airport))

    def route(self, src, dst, label):
        ids = self.lookup(
            "get_route", Route(origin=point(src), destination=point(dst), mode="DRIVE")
        )
        if not ids:
            raise Unavailable("No routed duration for " + label)
        ref = ids[0]
        row = self.rows[ref]
        row.name = label
        # Conservative rounded allowance for pickup and traffic, on top of routed time.
        return ref, timedelta(minutes=ceil(row.details["seconds"] / 60 * 1.25) + 15)

    def stop(self, city, start, end, trip, activity):
        center = point(city.details)
        name = city.name + ", " + city.details["country"]
        hotels = self.lookup(
            "search_hotels",
            Stay(
                center=center,
                city=name,
                check_in=start,
                check_out=end,
                adults=trip.adults,
            ),
        )
        if activity.casefold() == "museum":
            activity = "museums"
        venues = self.lookup(
            "visit_hours",
            PlacesQuery(query=f"{activity} in {name}", center=center, radius_km=12),
        )
        if not venues and activity.casefold() in {
            "museum",
            "museums",
            "museum sightseeing",
        }:
            self.progress(
                "validate",
                "repair requested",
                message="No structured hours. Retry a city-specific museum search.",
            )
            venues = self.lookup(
                "visit_hours",
                PlacesQuery(
                    query=f"museums near {city.name} city center",
                    center=center,
                    radius_km=12,
                ),
            )
        for ref in venues:
            self.rows[ref].details["timeZone"] = {"id": city.details["timezone"]}
        forecast = self.lookup("forecast", Weather(center=center, start=start, end=end))
        if not forecast:
            trip.assumptions.append(
                f"{city.name} weather is uncertain. Recheck closer to departure."
            )
        else:
            trip.assumptions.append(
                f"See forecast {forecast[0]} for {city.name}. Weather is uncertain beyond the published dates."
            )
        if not hotels:
            raise Unavailable(
                f"No priced, geographically matched stay in {city.name} for {start} to {end}."
            )
        if forecast:
            rain = (
                self.rows[forecast[0]]
                .details["daily"]
                .get("precipitation_probability_max")
                or []
            )
            if any(p is not None and p >= 60 for p in rain):
                trip.assumptions.append(
                    f"Prefer indoor visits in {city.name} due to possible rain during the stay."
                )
                venues.sort(
                    key=lambda ref: any(
                        t in self.rows[ref].details.get("type", "").lower()
                        for t in ("park", "garden", "outdoor")
                    )
                )
        hotels.sort(
            key=lambda ref: (
                "hotel" not in self.rows[ref].name.casefold(),
                "hostel" in self.rows[ref].name.casefold(),
                self.rows[ref].amount,
            )
        )
        # Keep at least one low-rate contender even when its trade name lacks "hotel".
        cheapest = min(hotels, key=lambda ref: self.rows[ref].amount)
        if cheapest not in hotels[:2]:
            hotels.remove(cheapest)
            hotels.insert(1, cheapest)
        return hotels, venues

    def visits(self, candidate, city, hotel, venues, first, last, used):
        zone = ZoneInfo(city.details["timezone"])
        base = self.rows[hotel].details["gps_coordinates"]
        for i in range((last.date() - first.date()).days + 1):
            day = first.date() + timedelta(days=i)
            earliest = max(first, datetime.combine(day, time(8), zone))
            latest = min(last, datetime.combine(day, time(21), zone))
            if latest - earliest < timedelta(hours=2):
                continue
            for ref in venues:
                venue = self.rows[ref]
                if ref in used or venue.name in used:
                    continue
                hours = venue.details["regularOpeningHours"]
                starts = [
                    datetime.combine(day, time(h, m), zone)
                    for h in range(9, 20)
                    for m in (0, 30)
                ]
                duration = timedelta(minutes=90)
                windows = [
                    s
                    for s in starts
                    if earliest < s
                    and s + duration < latest
                    and inside_hours(hours, s, s + duration)
                ]
                if not windows:
                    continue
                dest = venue.details["location"]
                try:
                    out, t1 = self.route(base, dest, "Hotel → " + venue.name)
                    back, t2 = self.route(dest, base, venue.name + " → hotel")
                except Unavailable:
                    continue
                start = next(
                    (
                        s
                        for s in windows
                        if s - t1 >= earliest and s + duration + t2 <= latest
                    ),
                    None,
                )
                if not start:
                    continue
                end = start + duration
                candidate.items.extend(
                    [
                        Slot(evidence=out, start=start - t1, end=start),
                        Slot(evidence=ref, start=start, end=end),
                        Slot(evidence=back, start=end, end=end + t2),
                    ]
                )
                used.update([ref, venue.name])
                break

    def build(self, home, cities, legs, stops, hotels):
        plan = Candidate(items=legs.copy())
        used = set()
        buffer = airport_buffer()
        start_airport = endpoints(self.rows[legs[0].evidence], legs[0])[0]
        end_airport = endpoints(self.rows[legs[-1].evidence], legs[-1])[1]
        ref, duration = self.route(
            home.details, start_airport, "City center → departure airport"
        )
        arrive = legs[0].start - buffer
        plan.items.append(Slot(evidence=ref, start=arrive - duration, end=arrive))
        ref, duration = self.route(
            end_airport, home.details, "Arrival airport → home city center"
        )
        leave = legs[-1].end + airport_buffer(arrival=True)
        plan.items.append(Slot(evidence=ref, start=leave, end=leave + duration))
        for i, (city, hotel) in enumerate(zip(cities, hotels)):
            arrival, departure = legs[i : i + 2]
            land = endpoints(self.rows[arrival.evidence], arrival)[1]
            takeoff = endpoints(self.rows[departure.evidence], departure)[0]
            data = self.rows[hotel].details
            base = data["gps_coordinates"]
            zone = ZoneInfo(city.details["timezone"])
            ref, duration = self.route(land, base, city.name + " airport → hotel")
            leave = arrival.end.astimezone(zone) + airport_buffer(arrival=True)
            ready = leave + duration
            plan.items.append(Slot(evidence=ref, start=leave, end=ready))
            ref, duration = self.route(base, takeoff, city.name + " hotel → airport")
            arrive = departure.start.astimezone(zone) - buffer
            cutoff = arrive - duration
            plan.items.append(Slot(evidence=ref, start=cutoff, end=arrive))
            hours = data.get("check_in_information", {})
            if not all(
                k in hours for k in ("check_in_after_time", "check_out_before_time")
            ):
                plan.gaps.append(
                    "Confirm hotel check-in and checkout times at "
                    + self.rows[hotel].name
                )
            checkin = max(
                ready,
                datetime.combine(
                    arrival.end.date(),
                    time.fromisoformat(hours.get("check_in_after_time", "16:00")),
                    zone,
                ),
            )
            checkout = min(
                cutoff - timedelta(minutes=15),
                datetime.combine(
                    departure.start.date(),
                    time.fromisoformat(hours.get("check_out_before_time", "10:00")),
                    zone,
                ),
            )
            plan.items.append(Slot(evidence=hotel, start=checkin, end=checkout))
            if checkin.hour >= 22 or ready.date() > arrival.end.date():
                plan.gaps.append("Confirm late arrival with " + self.rows[hotel].name)
            self.visits(
                plan,
                city,
                hotel,
                stops[i][1],
                checkin + timedelta(minutes=30),
                checkout - timedelta(minutes=15),
                used,
            )
        return plan

    def assemble(self, trip, options, flight_ids, prompt=""):
        trip = trip.model_copy(deep=True)
        trip.assumptions = [
            s
            for s in trip.assumptions
            if not any(c.isdigit() for c in s)
            or not any(k in s.casefold() for k in ("$", "usd", "price", "cost", "fare"))
        ]
        trip.assumptions.extend(
            [
                f"City center endpoints. Allow {airport_buffer().seconds // 60} minutes before departure and {airport_buffer(arrival=True).seconds // 60} minutes after landing.",
                "Car routes use OSRM driving time plus 25% and 15 minutes for pickup and traffic. Fares are unverified.",
                "Confirm the room type, early checkout, and luggage storage before check-in or after checkout.",
                "Visits last 90 minutes. Regular weekly hours exclude special closures. Confirm tickets, holiday hours, baggage and hotel fees.",
            ]
        )
        groups = []
        for legs in tickets({r: self.rows[r] for r in flight_ids}, trip):
            if (
                len(legs) != len(trip.destinations) + 1
                or legs[0].start.date() != trip.start
                or legs[-1].start.date() != trip.end
            ):
                continue
            if any(a.end.date() >= b.start.date() for a, b in pairwise(legs)):
                continue
            groups.append(legs)
        if not groups:
            raise Unavailable(
                "Need a dated flight for each city change and return, with a night in each destination."
            )
        # Prefer same-day arrivals and avoid overnight returns before ranking whole plans.
        groups.sort(
            key=lambda legs: (
                legs[-1].end.date() != trip.end,
                legs[-1].end.hour >= 21,
                legs[0].end.date() != trip.start,
                sum(
                    len(
                        self.rows[s.evidence].details["slices"][s.slice_index][
                            "segments"
                        ]
                    )
                    for s in legs
                ),
                legs[0].end.timestamp() - legs[-1].start.timestamp(),
            )
        )
        first = groups[0]
        pairs = [endpoints(self.rows[s.evidence], s) for s in first]
        home = self.resolve(trip.origin, pairs[0][0])
        cities = [
            self.resolve(name, pairs[i][1]) for i, name in enumerate(trip.destinations)
        ]
        for i, city in enumerate([home, *cities]):
            if distance_km(city.details, pairs[i][0]) > 100:
                raise Unavailable("Departure airport is outside " + city.name)
        if distance_km(home.details, pairs[-1][1]) > 100:
            raise Unavailable("Return does not reach the origin city.")
        trip.destinations = [city.name for city in cities]
        if trip.currency != "USD":
            self.lookup("currency_rate", FX(base="USD", target=trip.currency))
        stops = [
            self.stop(
                city,
                first[i].end.date(),
                first[i + 1].start.date(),
                trip,
                options.activity,
            )
            for i, city in enumerate(cities)
        ]
        candidates = []
        for hotels in product(*(s[0][: 2 if len(stops) == 1 else 1] for s in stops)):
            for legs in groups[:2]:
                if [(s.start.date(), s.end.date()) for s in legs] != [
                    (s.start.date(), s.end.date()) for s in first
                ]:
                    continue
                try:
                    candidate = self.build(home, cities, legs, stops, hotels)
                except Unavailable as exc:
                    self.progress("validate", "rejected", message=str(exc))
                    continue
                candidates.append(candidate)
            if len(candidates) >= 4:
                break
        if not candidates:
            raise Unavailable("No connected journey within the route budget.")
        result = optimize(
            Finish(trip=trip, candidates=candidates, priority=options.priority),
            self.rows,
            complete=True,
            prompt=prompt,
        )
        if result["selected"]["issues"]:
            self.progress(
                "validate",
                "unresolved",
                message=f"No issue-free match among {len(candidates)} checked schedules. Inspect conflicts and missing evidence.",
            )
        for i, choice in enumerate([result["selected"], *result["alternatives"]]):
            self.progress(
                "validate",
                "checked",
                candidate=i + 1,
                issues=choice["issues"],
                gaps=choice["gaps"],
            )
        return result
