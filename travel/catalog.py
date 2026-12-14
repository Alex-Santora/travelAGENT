"""Read-only travel providers. API keys and upstream error bodies never enter reports."""

import os
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode

import httpx
from openai import APIError

from . import kiwi, llm
from .fares import matches_search
from .geography import distance_km
from .models import FX, Evidence, Flight, PlacesQuery, Query, Route, Stay, Weather
from .serp_flights import (
    airport_data,
    airport_details,
    airport_suggestions,
    flight_offers,
)


class Unavailable(ValueError):
    pass


def key(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise Unavailable(f"Configure {name} on the backend.")
    return value


def record(kind, name, provider, source=None, details=None, **fields):
    return Evidence(
        kind=kind,
        name=name,
        provider=provider,
        source=source,
        details=details or {},
        retrieved=datetime.now(UTC),
        **fields,
    )


def pick(data, *names):
    return {name: data[name] for name in names if data.get(name) is not None}


def within_search_area(point, args):
    return distance_km(args.center.model_dump(), point) <= args.radius_km


def parse_clock(value):
    text = "".join(value.upper().split())
    for fmt in ("%I:%M%p", "%I%p", "%H:%M"):
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            continue
    return None


def weekly_periods(hours):
    periods = []
    for day, name in enumerate(
        ["sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday"]
    ):
        window = hours.get(name)
        if not isinstance(window, str):
            continue
        if window.lower() == "open 24 hours":
            window = "00:00-00:00"
        for span in window.replace("–", "-").split(","):
            start, _, end = span.partition("-")
            first, last = parse_clock(start), parse_clock(end)
            if first is not None and last is not None:
                periods.append(
                    {
                        "open": {
                            "day": day,
                            "hour": first.hour,
                            "minute": first.minute,
                        },
                        "close": {
                            "day": (day + int(last <= first)) % 7,
                            "hour": last.hour,
                            "minute": last.minute,
                        },
                    }
                )
    return periods


class Providers:
    def __init__(self, http, ai=None):
        self.http = http
        self.ai = ai

    def unavailable_tools(self):
        missing = set()
        if not os.getenv("SERPAPI_API_KEY", "").strip():
            missing.add("search_published_hotels")
            if (
                os.getenv("TRAVEL_STAY_PROVIDER") != "duffel"
                or not os.getenv("DUFFEL_ACCESS_TOKEN", "").strip()
            ):
                missing.add("search_hotels")
            if self.ai is None or llm.provider() != "openai":
                missing.add("search_web")
        return missing

    def request(self, method, url, **kwargs):
        kwargs.setdefault("headers", {}).setdefault("User-Agent", "travelAGENT/2.0")
        for attempt in range(2):
            try:
                response = self.http.request(method, url, **kwargs)
            except httpx.TransportError as exc:
                if method == "GET" and attempt == 0:
                    continue
                raise Unavailable(
                    f"Provider connection failed ({type(exc).__name__})."
                ) from None
            if (
                response.status_code in {408, 429, 500, 502, 503, 504}
                and attempt == 0
                and method == "GET"
            ):
                retry = response.headers.get("Retry-After", "1")
                try:
                    wait = (
                        float(retry)
                        if retry.isdigit()
                        else (
                            parsedate_to_datetime(retry) - datetime.now(UTC)
                        ).total_seconds()
                    )
                except (TypeError, ValueError, OverflowError):
                    wait = 1
                if wait <= 3:
                    time.sleep(max(0, wait))
                    continue
            if not response.is_success:
                raise Unavailable(
                    f"Provider returned HTTP {response.status_code}. Check access, coverage and quota."
                )
            try:
                data = response.json()
            except ValueError:
                raise Unavailable("Provider returned an unreadable response.") from None
            if not isinstance(data, dict):
                raise Unavailable("Provider returned an unexpected response format.")
            return data

    def resolve_location(self, a):
        params = {"name": a.query, "count": 5, "language": "en"}
        url = "https://geocoding-api.open-meteo.com/v1/search"
        data = self.request("GET", url, params=params)
        results = data.get("results", [])
        if not results and "," in a.query:
            city, *qualifiers = [word.strip().casefold() for word in a.query.split(",")]
            params["name"] = city
            params["count"] = 20
            data = self.request("GET", url, params=params)
            results = [
                r
                for r in data.get("results", [])
                if all(
                    q
                    in {
                        str(r.get(k, "")).casefold()
                        for k in ("country", "country_code", "admin1", "admin2")
                    }
                    for q in qualifiers
                )
            ]
        return [
            record(
                "location",
                r["name"],
                "Open-Meteo / GeoNames",
                url + "?" + urlencode(params),
                pick(
                    r,
                    "latitude",
                    "longitude",
                    "country",
                    "country_code",
                    "admin1",
                    "timezone",
                    "id",
                ),
            )
            for r in results[:5]
        ]

    def duffel(self, method, path, **kwargs):
        token = key("DUFFEL_ACCESS_TOKEN")
        if not token.startswith("duffel_live_"):
            raise Unavailable(
                "Production inventory requires a live Duffel token. Test tokens are disabled."
            )
        return self.request(
            method,
            "https://api.duffel.com" + path,
            headers={
                "Authorization": "Bearer " + token,
                "Duffel-Version": "v2",
                "Accept": "application/json",
            },
            **kwargs,
        )["data"]

    def serpapi(self, engine, **params):
        data = self.request(
            "GET",
            "https://serpapi.com/search.json",
            params={"engine": engine, "api_key": key("SERPAPI_API_KEY"), **params},
        )
        if data.get("error"):
            error = str(data["error"]).casefold()
            if "hasn't returned any results for this query" in error:
                return data
            if any(
                word in error for word in ("quota", "rate limit", "run out", "credits")
            ):
                raise Unavailable("SerpApi search quota or rate limit reached.")
            if "api key" in error:
                raise Unavailable("SerpApi rejected the configured credentials.")
            raise Unavailable("SerpApi could not complete the search.")
        return data

    def search_airports(self, a):
        provider = os.getenv("TRAVEL_FLIGHT_PROVIDER", "kiwi")
        if provider == "serpapi":
            return airport_suggestions(self.serpapi, a.query)
        if provider == "kiwi":
            query = a.query.split(",")[0].strip().casefold()
            return [
                record(
                    "airport",
                    airport["name"],
                    "airportsdata",
                    "https://github.com/mborsetti/airportsdata",
                    airport_details(code) | {"city_name": airport["city"]},
                )
                for code, airport in airport_data().items()
                if query
                in (
                    code.casefold(),
                    airport["city"].casefold(),
                    airport["name"].casefold(),
                )
            ][:8]
        rows = self.duffel("GET", "/places/suggestions", params={"query": a.query})
        return [
            record(
                "airport",
                p["name"],
                "Duffel Places",
                details=pick(
                    p,
                    "iata_code",
                    "iata_country_code",
                    "latitude",
                    "longitude",
                    "time_zone",
                    "city_name",
                    "type",
                )
                | {"airports": [x.get("iata_code") for x in p.get("airports") or []]},
            )
            for p in rows[:8]
        ]

    def search_flights(self, a):
        return [row for row in self._flight_offers(a) if matches_search(row, a)]

    def _flight_offers(self, a):
        provider = os.getenv("TRAVEL_FLIGHT_PROVIDER", "kiwi")
        if provider == "serpapi":
            return flight_offers(self.serpapi, a)
        if provider == "kiwi":
            message = "Flight price unavailable. Kiwi.com found no matching fares."
            try:
                rows = kiwi.flight_offers(self.http, a)
            except (
                httpx.HTTPError,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                IndexError,
            ):
                rows = []
                message = "Flight price unavailable. Kiwi.com search failed."
            if rows or not os.getenv("SERPAPI_API_KEY"):
                if not rows and message.endswith("search failed."):
                    raise Unavailable(message)
                return rows
            try:
                return flight_offers(self.serpapi, a)
            except Unavailable as exc:
                raise Unavailable(f"{message} Backup search: {exc}") from None
        if provider != "duffel":
            raise Unavailable("Unknown flight provider.")
        body = {
            "slices": [s.model_dump(mode="json") for s in a.slices],
            "passengers": [{"type": "adult"} for _ in range(a.adults)],
        }
        data = self.duffel(
            "POST",
            "/air/offer_requests",
            params={"return_offers": "true", "supplier_timeout": 15000},
            json={"data": body},
        )
        if data.get("live_mode") is not True:
            raise Unavailable("Provider did not confirm live flight inventory.")
        rows = []
        for offer in data["offers"]:
            if offer.get("live_mode") is False:
                continue
            slices = []
            for s in offer["slices"]:
                segments = []
                for seg in s["segments"]:
                    segments.append(
                        pick(
                            seg,
                            "departing_at",
                            "arriving_at",
                            "duration",
                            "marketing_carrier_flight_number",
                        )
                        | {
                            "origin": pick(
                                seg["origin"],
                                "iata_code",
                                "time_zone",
                                "latitude",
                                "longitude",
                            ),
                            "destination": pick(
                                seg["destination"],
                                "iata_code",
                                "time_zone",
                                "latitude",
                                "longitude",
                            ),
                            "airline": seg["marketing_carrier"]["name"],
                            "baggage": [
                                p.get("baggages") for p in seg.get("passengers", [])
                            ],
                        }
                    )
                slices.append({"duration": s.get("duration"), "segments": segments})
            rows.append(
                record(
                    "flight",
                    offer["owner"]["name"]
                    + " · "
                    + " / ".join(s.origin + "–" + s.destination for s in a.slices),
                    "Duffel Flights",
                    details=pick(offer, "id", "expires_at", "conditions")
                    | {"slices": slices, "adults": a.adults},
                    amount=offer["total_amount"],
                    currency=offer["total_currency"],
                    basis="party total",
                    price_status="live quote",
                    availability="offered at retrieval",
                )
            )
        cheapest = sorted(rows, key=lambda r: (r.currency, r.amount))
        fewest = sorted(
            cheapest, key=lambda r: sum(len(s["segments"]) for s in r.details["slices"])
        )
        options = {r.details["id"]: r for r in cheapest[:4] + fewest[:2]}
        return list(options.values())

    def search_hotels(self, a):
        if os.getenv("TRAVEL_STAY_PROVIDER") != "duffel":
            return self.search_published_hotels(a)
        body = {
            "rooms": a.rooms,
            "guests": [{"type": "adult"} for _ in range(a.adults)],
            "check_in_date": str(a.check_in),
            "check_out_date": str(a.check_out),
            "location": {"radius": 8, "geographic_coordinates": a.center.model_dump()},
        }
        data = self.duffel("POST", "/stays/search", json={"data": body})
        rows = []
        for result in data["results"]:
            hotel = result["accommodation"]
            if result.get("live_mode") is False or data.get("live_mode") is False:
                raise Unavailable("Test stay results rejected.")
            rows.append(
                record(
                    "hotel",
                    hotel["name"],
                    "Duffel Stays",
                    hotel.get("website"),
                    a.model_dump(mode="json")
                    | pick(hotel, "location", "check_in_information", "rooms")
                    | pick(
                        result,
                        "expires_at",
                        "cheapest_rate_due_at_accommodation_amount",
                        "cheapest_rate_due_at_accommodation_currency",
                    )
                    | {
                        "search_result_id": result["id"],
                        "room_count": a.rooms,
                        "rooms": hotel.get("rooms") or [],
                    },
                    amount=result["cheapest_rate_total_amount"],
                    currency=result["cheapest_rate_currency"],
                    basis="party total",
                    price_status="live quote",
                    availability="available at search, cheapest rate",
                )
            )
        choices = sorted(rows, key=lambda r: (r.currency, r.amount))[:5]
        if choices:
            best = choices[0]
            ref = best.details["search_result_id"]
            try:
                rates = self.duffel(
                    "POST", f"/stays/search_results/{ref}/actions/fetch_all_rates"
                )
                best.details["rooms"] = rates["accommodation"].get("rooms", [])
            except Unavailable as exc:
                best.details["rate_details_unavailable"] = str(exc)
        return choices

    def search_published_hotels(self, a):
        # Google Hotels search is an alternative for users without Duffel Stays approval.
        if a.rooms != 1:
            raise Unavailable("Published hotel comparison supports a single room.")
        data = self.serpapi(
            "google_hotels",
            q=f"Hotels in {a.city}" if a.city else "Hotels",
            ll=f"@{a.center.latitude},{a.center.longitude},13z",
            no_cache="true",
            hl="en",
            check_in_date=str(a.check_in),
            check_out_date=str(a.check_out),
            adults=a.adults,
            currency="USD",
        )
        rows = []
        metadata = data.get("search_metadata", {})
        created = metadata.get("created_at")
        if (
            created
            and not 0
            <= (
                datetime.now(UTC)
                - datetime.fromisoformat(created.replace(" UTC", "+00:00"))
            ).total_seconds()
            < 300
        ):
            raise Unavailable("Dated hotel search has expired.")
        for p in data.get("properties", []):
            coords = p.get("gps_coordinates")
            if (
                not coords
                or distance_km(a.center.model_dump(), coords) > 12
                or p.get("type", "hotel") != "hotel"
            ):
                continue
            rate = p.get("total_rate") or {}
            price = rate.get("extracted_after_taxes_fees", rate.get("extracted_lowest"))
            if type(price) not in (int, float) or not 0 < price < float("inf"):
                continue
            hours = {}
            for key_name, field in [
                ("check_in_time", "check_in_after_time"),
                ("check_out_time", "check_out_before_time"),
            ]:
                if clock := parse_clock(p.get(key_name, "")):
                    hours[field] = clock.isoformat()
            rows.append(
                record(
                    "hotel",
                    p["name"],
                    "Google Hotels via SerpApi",
                    p.get("link") or metadata.get("google_hotels_url"),
                    a.model_dump(mode="json")
                    | {
                        "check_in_information": hours,
                        "taxes_included": "extracted_after_taxes_fees" in rate,
                    }
                    | pick(
                        p,
                        "gps_coordinates",
                        "total_rate",
                        "check_in_time",
                        "check_out_time",
                    )
                    | pick(data.get("search_metadata", {}), "created_at"),
                    amount=price,
                    currency="USD" if price is not None else None,
                    basis="party total",
                    price_status="published" if price is not None else "unavailable",
                    availability="Availability and final price require confirmation with the seller",
                )
            )
        return sorted(rows, key=lambda r: r.amount)[:5]

    def forecast(self, a):
        url = "https://api.open-meteo.com/v1/forecast"
        start = max(date.today(), a.start)
        end = min(date.today() + timedelta(days=15), a.end)
        if end < start:
            raise Unavailable("Weather uncertain outside the 16-day forecast window.")
        params = {
            **a.center.model_dump(),
            "start_date": str(start),
            "end_date": str(end),
            "daily": "temperature_2m_max,precipitation_probability_max",
            "timezone": "auto",
        }
        data = self.request("GET", url, params=params)
        if not data.get("daily", {}).get("time"):
            return []
        return [
            record(
                "weather",
                "Daily forecast",
                "Open-Meteo",
                url + "?" + urlencode(params),
                pick(data, "daily", "daily_units", "timezone"),
            )
        ]

    def visit_hours(self, a):
        """Discover venues with structured weekly hours. Never infer hours from prose."""
        data = self.serpapi(
            "google_maps",
            q=a.query,
            hl="en",
            ll=f"@{a.center.latitude},{a.center.longitude},13z",
        )
        created = data.get("search_metadata", {}).get("created_at")
        rows = []
        for place in data.get("local_results", []) or [data.get("place_results") or {}]:
            coords = place.get("gps_coordinates")
            hours = place.get("operating_hours")
            if (
                not coords
                or not within_search_area(coords, a)
                or not isinstance(hours, dict)
                or not place.get("title")
            ):
                continue
            periods = weekly_periods(hours)
            if (
                not periods
                or "permanently closed" in str(place.get("hours", "")).lower()
            ):
                continue
            link = (
                "https://www.google.com/maps/search/?"
                + urlencode(
                    {
                        "api": 1,
                        "query": place["title"],
                        "query_place_id": place["place_id"],
                    }
                )
                if place.get("place_id")
                else place.get("website")
            )
            if link:
                rows.append(
                    record(
                        "place",
                        place["title"],
                        "Google Maps via SerpApi",
                        link,
                        pick(place, "address", "website", "operating_hours", "type")
                        | {
                            "location": coords,
                            "regularOpeningHours": {"periods": periods},
                            "search_created_at": created,
                        },
                    )
                )
        return rows[:10]

    def search_places(self, a):
        if os.getenv("TRAVEL_MAP_PROVIDER") != "google":
            params = {
                "lat": a.center.latitude,
                "lon": a.center.longitude,
                "limit": 6,
                "lang": "en",
            }
            if a.osm_tag:
                params.update(osm_tag=a.osm_tag, radius=min(50, a.radius_km))
                url = "https://photon.komoot.io/reverse"
            else:
                params["q"] = a.query
                url = "https://photon.komoot.io/api/"
            data = self.request("GET", url, params=params)
            rows = []
            for f in data.get("features", []):
                props = f["properties"]
                osm_type = {"N": "node", "W": "way", "R": "relation"}.get(
                    props.get("osm_type")
                )
                if (
                    not props.get("name")
                    or not osm_type
                    or not props.get("osm_id")
                    or props.get("osm_key") in ("place", "boundary")
                ):
                    continue
                lon, lat = f["geometry"]["coordinates"]
                if not within_search_area({"latitude": lat, "longitude": lon}, a):
                    continue
                rows.append(
                    record(
                        "place",
                        props["name"],
                        "Photon / OpenStreetMap",
                        f"https://www.openstreetmap.org/{osm_type}/{props['osm_id']}",
                        pick(
                            props,
                            "country",
                            "state",
                            "city",
                            "street",
                            "osm_key",
                            "osm_value",
                        )
                        | {"location": {"latitude": lat, "longitude": lon}},
                    )
                )
            return rows
        url = "https://places.googleapis.com/v1/places:searchText"
        mask = "id,displayName,primaryType,formattedAddress,location,websiteUri,googleMapsUri,regularOpeningHours,timeZone,businessStatus,reservable"
        data = self.request(
            "POST",
            url,
            headers={
                "X-Goog-Api-Key": key("GOOGLE_MAPS_API_KEY"),
                "X-Goog-FieldMask": ",".join("places." + v for v in mask.split(",")),
            },
            json={
                "textQuery": a.query,
                "pageSize": 5,
                "locationBias": {
                    "circle": {
                        "center": a.center.model_dump(),
                        "radius": min(50000, a.radius_km * 1000),
                    }
                },
            },
        )
        return [
            record(
                "place",
                p["displayName"]["text"],
                "Google Maps",
                p.get("websiteUri") or p.get("googleMapsUri"),
                pick(p, *mask.split(",")),
            )
            for p in data.get("places", [])
            if p.get("location") and within_search_area(p["location"], a)
        ]

    def get_route(self, a):
        if os.getenv("TRAVEL_MAP_PROVIDER") != "google" and a.mode in ("DRIVE", "WALK"):
            coords = ";".join(
                f"{p.longitude},{p.latitude}" for p in [a.origin, a.destination]
            )
            base = (
                "https://router.project-osrm.org"
                if a.mode == "DRIVE"
                else "https://routing.openstreetmap.de/routed-foot"
            )
            url = base + "/route/v1/driving/" + coords
            data = self.request("GET", url, params={"overview": "false"})
            return [
                record(
                    "route",
                    a.mode.title() + " route",
                    "OSRM / OpenStreetMap",
                    url,
                    a.model_dump(mode="json")
                    | {"seconds": r["duration"], "meters": r["distance"]},
                )
                for r in data.get("routes", [])[:1]
            ]
        if os.getenv("TRAVEL_MAP_PROVIDER") != "google":
            raise Unavailable(
                "No dated transit feed. Research the operator and timetable."
            )
        body = {
            "origin": {"location": {"latLng": a.origin.model_dump()}},
            "destination": {"location": {"latLng": a.destination.model_dump()}},
            "travelMode": a.mode,
        }
        if a.departure and a.mode != "WALK":
            body["departureTime"] = a.departure.isoformat()
        url = "https://routes.googleapis.com/directions/v2:computeRoutes"
        data = self.request(
            "POST",
            url,
            json=body,
            headers={
                "X-Goog-Api-Key": key("GOOGLE_MAPS_API_KEY"),
                "X-Goog-FieldMask": "routes.duration,routes.distanceMeters,routes.travelAdvisory.transitFare,routes.legs.steps.transitDetails",
            },
        )
        rows = []
        for r in data.get("routes", [])[:3]:
            fare = (r.get("travelAdvisory") or {}).get("transitFare")
            amount = (
                Decimal(fare.get("units", 0)) + Decimal(fare.get("nanos", 0)) / 10**9
                if fare
                else None
            )
            details = a.model_dump(mode="json") | {
                "seconds": float(r["duration"][:-1]),
                "meters": r["distanceMeters"],
                "transit": [
                    step["transitDetails"]
                    for leg in r.get("legs", [])
                    for step in leg.get("steps", [])
                    if "transitDetails" in step
                ],
            }
            rows.append(
                record(
                    "route",
                    a.mode.title() + " route",
                    "Google Maps Routes",
                    details=details,
                    amount=amount,
                    currency=fare["currencyCode"] if fare else None,
                    basis="per traveler" if fare else "unknown",
                    price_status="published" if fare else "unavailable",
                )
            )
        return rows

    def search_web(self, a):
        if os.getenv("SERPAPI_API_KEY"):
            data = self.request(
                "GET",
                "https://serpapi.com/search.json",
                params={
                    "engine": "google",
                    "no_cache": "true",
                    "q": a.query,
                    "api_key": key("SERPAPI_API_KEY"),
                },
            )
            if data.get("error"):
                raise Unavailable("Web search provider reported an error.")
            return [
                record(
                    "web",
                    p["title"],
                    "Google via SerpApi",
                    p["link"],
                    pick(p, "snippet", "date") | {"query": a.query},
                )
                for p in data.get("organic_results", [])[:5]
            ]
        if self.ai is None or llm.provider() != "openai":
            raise Unavailable(
                "Web research unavailable. Operator schedules, hours and fees may need verification."
            )
        try:
            result = self.ai.responses.create(
                model=os.getenv("OPENAI_SEARCH_MODEL", "gpt-4.1-mini"),
                tools=[{"type": "web_search"}],
                tool_choice="required",
                input="Find official sources for this travel query. Give concise cited findings. "
                + a.query,
            )
        except APIError as exc:
            raise Unavailable(
                f"OpenAI web search failed ({getattr(exc, 'status_code', None) or 'connection'})."
            ) from None
        rows = []
        if not any(x.type == "web_search_call" for x in result.output):
            raise Unavailable("No web search was executed.")
        for msg in result.output:
            for part in getattr(msg, "content", []) or []:
                for cite in getattr(part, "annotations", []) or []:
                    if cite.type == "url_citation" and all(
                        r.source != cite.url for r in rows
                    ):
                        rows.append(
                            record(
                                "web",
                                cite.title or cite.url,
                                "OpenAI web search",
                                cite.url,
                                {
                                    "research_summary": part.text[
                                        max(
                                            0,
                                            part.text.rfind("\n", 0, cite.start_index)
                                            + 1,
                                        ) : cite.start_index
                                    ][-1200:]
                                    or part.text[:400],
                                    "publication_date": "unverified",
                                    "query": a.query,
                                },
                            )
                        )
        return rows[:5]

    def currency_rate(self, a):
        url = "https://api.frankfurter.dev/v1/latest"
        params = {"base": a.base, "symbols": a.target}
        data = self.request("GET", url, params=params)
        return [
            record(
                "fx",
                a.base + "/" + a.target,
                "Frankfurter",
                url + "?" + urlencode(params),
                {
                    "base": a.base,
                    "target": a.target,
                    "rate": data["rates"][a.target],
                    "date": data["date"],
                },
            )
        ]


TOOLS = {
    "forecast": (
        Weather,
        "Check daily forecast at a resolved location within the next 16 days.",
    ),
    "resolve_location": (
        Query,
        "Find matching cities, countries and geographic coordinates. Disambiguate by region.",
    ),
    "search_airports": (Query, "Find airports and metropolitan IATA codes for a city."),
    "search_flights": (
        Flight,
        "Use exact airport IATA codes and adult count. Include outbound and return slices in ONE call for round trips. Each result is one party fare.",
    ),
    "search_hotels": (
        Stay,
        "Search hotels for dates, coordinates and occupancy. SerpApi returns published prices for one room.",
    ),
    "search_published_hotels": (
        Stay,
        "Compare dated published hotel prices via SerpApi when live inventory is unavailable.",
    ),
    "search_places": (
        PlacesQuery,
        "Find named attractions, restaurants or requested activities with location and usual hours.",
    ),
    "get_route": (
        Route,
        "Look up actual travel duration and available transit details. Supply verified endpoint coordinates.",
    ),
    "search_web": (
        Query,
        "Research official operator timetables, venue websites, events, and open-ended destinations. Include dates and location.",
    ),
    "currency_rate": (
        FX,
        "Get a published exchange rate to convert party costs into the budget currency.",
    ),
}
