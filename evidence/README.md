# Execution evidence

## M5 live evaluation · December 13, 2026

- [Latest full planner run](m5/agent/) and [same-model no-tool responses](m5/baseline/). Each directory contains the original F1–F8 and C1–C4 requests and the captured results. The planner reports came from Streamlit chat and the live FastAPI backend.
- [First M5 planner batch](m5/agent-first-pass/) and [second M5 planner batch](m5/agent-second-pass/). Attempts were retained in full.
- [Washington budget follow-up](m5/follow-up/agent/F7.json) and [Lisbon–Madrid live check](m5/lisbon-madrid.json). These runs are separate from the 12-case scores.
- [Measurement rules, comparison table, and verification results](../docs/M5-evaluation.md).

## Two-key live checks · December 13, 2026

[Seattle and San Francisco](evaluation/F1.json), [the USD 25 ceiling](evaluation/C1.json) and [Lisbon and Madrid](review-lisbon-madrid.json) were entered in Streamlit AppTest through the real FastAPI streaming endpoint. Find `request`, `trace`, `evidence`, `selected`, `alternatives`, `metrics` and `elapsed_seconds`. Compare each flight's provider excerpt, hotel total, weekly hours and route seconds by evidence ID. The examples use fictional traveler allowances. They are distinct from price quotes.

[All twelve original cases](evaluation/) and [follow-up attempts](evaluation-retry/) include failures. [Evaluation notes](../docs/M2-checklist.md) give the denominators and audit criteria. The [no-tool comparison](evaluation/standalone.json) is unverified model output and is excluded from planner evidence.

Earlier development captures show [an after-midnight return](m2-domestic.json), [a checkout ordering bug](m2-lisbon-madrid.json) and [a false requirement warning](review-domestic.json). The newer captures above supersede these. The original 90-minute postflight allowance was changed to 60 minutes, with a separate 90-minute departure allowance. The successful domestic example selected a different ticket.

## Historical flight checks before the two-key workflow

The Streamlit AppTest driver entered trip requests in the same chat input as a browser user. It launched a real FastAPI server, used Groq's hosted GPT-OSS 20B and called Kiwi's public MCP. These files preserve selected response fields and omit credentials, headers and conversation IDs.

- [Round trip](groq-kiwi-round-trip.json) — STN to DUB, March 16–19, 2027, two adults. Compare the `search_flights` inputs, the selected E1 offer, `provider_response_excerpt`, `ledger` and `metric`. Kiwi returned USD 186 for the party. The two flights appear under one charge.
- [Trip with a lodging request](groq-kiwi-with-stay.json) — the April 13–16 London Stansted to Dublin trip returned USD 150 for two adults. The price covers flights only. Hotel rates and web research were unavailable. The requested museum visit was not scheduled.
- [Unavailable fare](groq-kiwi-unavailable.json) — a request beyond the airline booking window. The ledger is empty and the party subtotal is incomplete.

These are historical search results. Seller links can expire. The planner never imports a saved fare.

## Earlier provider tests with a simulated model

The [one-way](kiwi-ui-oneway-model-double.json), [round-trip](kiwi-ui-model-double.json) and [unavailable](kiwi-ui-unavailable-model-double.json) tests exercised live Kiwi.com with scripted tool choices. They do not verify a hosted model.

## Original simulation

[Scenario A](scenario-A.json), its [screenshot](scenario-A.png), [scenario B](scenario-B.json) and [scenario C](scenario-C.json) used the original simulated catalog. They are retained solely for comparing prototype behavior.
