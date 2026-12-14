import base64
import json
import os
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import streamlit as st

ASSETS = Path(__file__).resolve().parent / "assets"
MARK = str(ASSETS / "travelAGENT.png")
API = os.getenv("TRAVEL_API_URL", "http://127.0.0.1:8000").rstrip("/")
KINDS = {
    "flight": ("Flight", "✈"),
    "hotel": ("Stay", "▣"),
    "route": ("Transfer", "↗"),
    "place": ("Activity", "◎"),
    "web": ("Activity lead", "◎"),
    "break": ("Break", "·"),
}

st.set_page_config(
    page_title="travelAGENT",
    page_icon=MARK,
    layout="wide",
    menu_items={"About": "Research and compare sourced travel itineraries."},
)


def source_link(row):
    url = row.get("source") or ""
    try:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            return ""
    except ValueError:
        return ""
    label = {
        "Kiwi.com": "View fare on Kiwi.com",
        "Google Flights via SerpApi": "View Google Flights search",
        "Google Hotels via SerpApi": "View hotel source",
    }.get(row["provider"], "View source")
    return (
        f'<a href="{escape(url, quote=True)}" target="_blank" rel="noopener noreferrer"'
        f' aria-label="{escape(label + " for " + row["name"], quote=True)}">{label} ↗</a>'
    )


def price(row):
    if row["amount"] is None:
        return "Price unknown", "unknown"
    amount = f"{row['currency']} {row['amount']}"
    label, style = {
        "live quote": ("Provider quote", "verified"),
        "published": ("Published snapshot", "verified"),
        "estimate": ("Estimate", "estimated"),
        "estimated": ("Estimate", "estimated"),
    }.get(row["price_status"], ("Price to confirm", "unknown"))
    return f"{amount} · {label}", style


def local_time(stamp):
    return datetime.fromisoformat(stamp).strftime("%H:%M")


def card(event, row, *, checkout=False):
    kind = event["kind"]
    label, icon = KINDS[kind]
    start, end = event["start"], event["end"]
    title = event["name"]
    subtitle = ""
    badge = link = provider = ""
    span = f"{local_time(start)}–{local_time(end)}"
    if end[:10] != start[:10]:
        span = f"{local_time(start)}–{local_time(end)} ({date.fromisoformat(end[:10]):%b %d})"
    if row:
        link, provider = source_link(row), row["provider"]
        data = row["details"]
        cost, style = price(row)
        if kind == "flight":
            segments = data["slices"][event["slice_index"]]["segments"]
            origin, destination = segments[0]["origin"], segments[-1]["destination"]
            title = f"{origin['iata_code']} → {destination['iata_code']}"
            subtitle = " · ".join(
                f"{s['airline']} {s.get('marketing_carrier_flight_number') or ''}".strip()
                for s in segments
            )
            subtitle += (
                " · Nonstop"
                if len(segments) == 1
                else f" · {len(segments) - 1} stop(s)"
            )
            if len(data["slices"]) > 1:
                cost += (
                    " · Whole ticket" if event["slice_index"] == 0 else " · Same ticket"
                )
        elif kind == "hotel":
            label = "Checkout" if checkout else "Check-in"
            span = local_time(end if checkout else start)
            nights = (
                date.fromisoformat(end[:10]) - date.fromisoformat(start[:10])
            ).days
            subtitle = f"{nights} night(s) · {data['adults']} adult(s)"
            if checkout:
                cost = ""
        elif kind == "route":
            subtitle = (
                f"{data['mode'].title()} · {data['seconds'] / 60:.0f} min routed"
                f" · {data['meters'] / 1000:.1f} km"
            )
        else:
            subtitle = data.get("address") or data.get("formattedAddress") or ""
        if cost:
            badge = f'<span class="ta-price {style}">{escape(cost)}</span>'
    timing = "Provider time" if kind == "flight" else "Planned local time"
    st.html(
        f'<article class="ta-card ta-{kind}">'
        f'<div class="ta-clock"><strong>{escape(span)}</strong><small>{timing}</small></div>'
        f'<div class="ta-card-main"><div class="ta-kind"><span aria-hidden="true">{icon}</span> {label}</div>'
        f'<div class="ta-card-title">{escape(title)}</div>'
        f'<div class="ta-detail">{escape(subtitle)}</div></div>'
        f'<div class="ta-card-meta">{badge}<small>{escape(provider)}</small>{link}</div></article>'
    )


def timeline(choice, trip, evidence):
    days = defaultdict(list)
    for item in choice["items"]:
        days[item["start"][:10]].append((item, False))
        if item["kind"] == "hotel" and item["start"][:10] != item["end"][:10]:
            days[item["end"][:10]].append((item, True))
    if not days:
        st.info(
            "There are no sourced items to schedule yet. See the unresolved details below."
        )
        return
    first = min(date.fromisoformat(trip["start"]), date.fromisoformat(min(days)))
    last = max(date.fromisoformat(trip["end"]), date.fromisoformat(max(days)))
    day_count = (last - first).days + 1
    offsets = (
        range(day_count)
        if day_count <= 31
        else sorted((date.fromisoformat(day) - first).days for day in days)
    )
    if day_count > 31:
        st.caption("Showing the dates that have sourced itinerary items.")
    for offset in offsets:
        day = first + timedelta(days=offset)
        items = days[day.isoformat()]
        st.html(
            f'<h4 class="ta-day"><span>Day {offset + 1}</span>{day:%A, %b} {day.day}</h4>'
        )
        if not items:
            st.caption("No sourced activity or journey scheduled.")
        for item, checkout in sorted(
            items, key=lambda entry: entry[0]["end" if entry[1] else "start"][11:16]
        ):
            card(item, evidence.get(item["evidence"]), checkout=checkout)


def budget_summary(choice, trip):
    currency = choice["currency"]
    known = choice["known_total"]
    planned = choice.get("planning_subtotal")
    ceiling = trip.get("budget")
    columns = st.columns(3)
    columns[0].metric(
        "Provider-priced subtotal",
        f"{currency} {known}" if known is not None else "Unknown",
    )
    columns[1].metric(
        "With planning reserves", f"{currency} {planned}" if planned else "—"
    )
    columns[2].metric(
        "Trip budget", f"{currency} {ceiling}" if ceiling is not None else "—"
    )
    compare = planned or known
    if ceiling is not None and compare is not None:
        percentage = Decimal(compare) / Decimal(ceiling)
        description = (
            "Priced items and reserves exceed the budget."
            if percentage > 1 and planned
            else "Priced items exceed the budget."
            if percentage > 1
            else "Recorded costs fit the ceiling. Confirm remaining costs before booking."
        )
        st.progress(
            min(1.0, float(percentage)),
            text=f"{percentage:.0%} of budget · {description}",
        )
    st.caption(
        "Provider prices were checked at search time. Reserves are traveler estimates. Unknown costs are excluded."
    )
    if choice["costs"] or choice.get("reserves"):
        with st.expander("Cost breakdown"):
            if choice["costs"]:
                st.dataframe(
                    [
                        {
                            "Item": line["item"],
                            "Status": line["status"].title(),
                            f"Party cost ({currency})": line["converted_party_cost"],
                        }
                        for line in choice["costs"]
                    ],
                    hide_index=True,
                )
            if choice.get("reserves"):
                st.dataframe(
                    [
                        {
                            "Traveler estimate": line["assumption"],
                            "Units": line["units"],
                            f"Reserve ({currency})": line["amount"],
                        }
                        for line in choice["reserves"]
                    ],
                    hide_index=True,
                )


def findings(choice):
    for issue in choice["issues"]:
        st.error(issue)
    if choice["gaps"]:
        with st.expander("Unresolved trip details", expanded=True):
            for gap in choice["gaps"]:
                st.write("• " + gap)


def results(report):
    evidence = report["evidence"]
    if "question" in report:
        st.write(report["question"])
    if "incomplete" in report:
        st.warning(report["incomplete"])
    if "selected" in report:
        trip, selected = report["trip"], report["selected"]
        route = " → ".join([trip["origin"], *trip["destinations"]])
        st.subheader(route)
        st.caption(
            f"{trip['start']} to {trip['end']} · {trip['adults']} adult(s) · Times shown in each stop’s local time"
        )
        budget_summary(selected, trip)
        st.markdown("### Day-by-day itinerary")
        timeline(selected, trip, evidence)
        findings(selected)
        if trip["assumptions"]:
            with st.expander("Planning assumptions"):
                for assumption in trip["assumptions"]:
                    st.write("• " + assumption)
        if report["alternatives"]:
            st.markdown("### Alternative schedules")
            for index, choice in enumerate(report["alternatives"], 1):
                price_label = choice.get("planning_subtotal") or choice["known_total"]
                cost = (
                    f"{choice['currency']} {price_label}"
                    if price_label is not None
                    else "Price unknown"
                )
                price_scope = (
                    " with reserves" if choice.get("planning_subtotal") else " priced"
                )
                state = " · Needs review" if choice["issues"] else ""
                with st.expander(
                    f"Option {index} · {cost}{price_scope if price_label is not None else ''}{state}"
                ):
                    budget_summary(choice, trip)
                    timeline(choice, trip, evidence)
                    findings(choice)
    with st.expander(f"Sources and search alternatives ({len(evidence)})"):
        if not evidence:
            st.caption("No sources were returned for this turn.")
        for ref, row in evidence.items():
            st.text(f"{ref} · {row['name']}")
            st.caption(
                f"{row['provider']} · Retrieved {row['retrieved']} · {row['availability']}"
            )
            if link := source_link(row):
                st.html(link)
            if excerpt := row["details"].get("research_summary") or row["details"].get(
                "snippet"
            ):
                st.text(excerpt)
        if evidence:
            st.json(evidence, expanded=False)
    with st.expander("travelAGENT research activity"):
        st.caption(
            f"{report['provider']} · {report['model']} · {report['api_mode'] or 'No model response'}"
        )
        st.json(report["trace"], expanded=False)


def restore_request():
    st.session_state.trip_prompt = st.session_state.pop("failed_prompt")


def research(prompt, progress):
    body = {"prompt": prompt, "conversation": st.session_state.get("conversation")}
    report = None
    with httpx.stream("POST", API + "/plan/stream", json=body, timeout=150) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if not line:
                continue
            event = json.loads(line)
            if event["event"] == "progress":
                data = event["data"]
                st.session_state.last_steps.append(data)
                progress.write(
                    f"{data['tool'].replace('_', ' ')} · {data['state']} {data.get('message', '')}"
                )
            elif event["event"] == "error":
                if event.get("status") == 404:
                    st.session_state.pop("conversation", None)
                raise ValueError(event["message"])
            elif event["event"] == "result":
                report = event["data"]
    if report is None:
        raise ValueError("The research stopped before a report arrived. Try again.")
    return report


icon_data = base64.b64encode(Path(MARK).read_bytes()).decode("ascii")
header = (ASSETS / "header.html").read_text(encoding="utf-8")
st.html(ASSETS / "travel.css")
st.html(header.replace("{{mark}}", icon_data), unsafe_allow_javascript=True)

with st.sidebar:
    st.markdown("### travelAGENT")
    if st.button("New trip"):
        for key in ("conversation", "failed_prompt", "trip_prompt", "last_steps"):
            st.session_state.pop(key, None)
        st.session_state.turns = []
        st.rerun()
    st.caption(
        "Planning only. Confirm prices, schedules and availability with each provider."
    )

for prompt, report in st.session_state.setdefault("turns", []):
    st.chat_message("user").write(prompt)
    with st.chat_message("assistant", avatar=MARK):
        results(report)
if not st.session_state.turns:
    st.caption(
        "Try a round trip from Seattle to San Francisco, March 2–5, 2027, for one adult with a USD 2,000 budget, lodging and museums."
    )

if prompt := st.chat_input("Describe a trip or ask for a change", key="trip_prompt"):
    st.session_state.pop("failed_prompt", None)
    st.session_state.last_steps = []
    st.chat_message("user").write(prompt)
    with st.chat_message("assistant", avatar=MARK):
        with st.status("Researching your trip…", expanded=False) as progress:
            try:
                report = research(prompt, progress)
            except (httpx.HTTPError, ValueError) as exc:
                st.session_state.failed_prompt = prompt
                if isinstance(exc, httpx.TimeoutException):
                    message = (
                        "Research took too long. Restore your request and try again."
                    )
                elif isinstance(exc, httpx.HTTPError):
                    message = "The planning service is unavailable. Try again shortly."
                else:
                    message = str(exc)
                progress.update(label="Research paused", state="error", expanded=False)
                st.error(f"travelAGENT couldn't finish this request. {message}")
            else:
                label = "Research complete"
                if "question" in report:
                    label = "One more trip detail"
                elif "incomplete" in report or report.get("selected", {}).get("issues"):
                    label = "Review trip details"
                progress.update(
                    label=label,
                    state="complete",
                    expanded=False,
                )
                st.session_state.conversation = report["conversation"]
                st.session_state.turns.append((prompt, report))
        if "failed_prompt" not in st.session_state:
            results(report)

if "failed_prompt" in st.session_state:
    st.button("Restore trip request", on_click=restore_request)
