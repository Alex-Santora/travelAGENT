# Execution evidence

## Live Groq and Kiwi.com runs

The Streamlit AppTest driver entered trip requests in the same chat input as a browser user. It launched a real FastAPI server, used Groq's hosted GPT-OSS 20B and called Kiwi's public MCP. Only the Groq credential was enabled. These files preserve selected response fields and omit credentials, headers and conversation IDs.

- [Round trip](groq-kiwi-round-trip.json) — STN to DUB, March 16–19, 2027, two adults. Compare the `search_flights` inputs, the selected E1 offer, `provider_response_excerpt`, `ledger` and `metric`. Kiwi returned USD 186 for the party. The two flights appear under one charge.
- [Trip with a lodging request](groq-kiwi-with-stay.json) — the April 13–16 London Stansted to Dublin trip returned USD 150 for two adults. The price covers flights only. Hotel rates and web research were unavailable. The requested museum visit was not scheduled.
- [Unavailable fare](groq-kiwi-unavailable.json) — a request beyond the airline booking window. The ledger is empty and the party subtotal is incomplete.

These are historical search results. Seller links can expire. The planner never imports a saved fare.

## Earlier provider tests with a simulated model

The [one-way](kiwi-ui-oneway-model-double.json), [round-trip](kiwi-ui-model-double.json) and [unavailable](kiwi-ui-unavailable-model-double.json) tests exercised live Kiwi.com with scripted tool choices. They do not verify a hosted model.

## Original simulation

[Scenario A](scenario-A.json), its [screenshot](scenario-A.png), [scenario B](scenario-B.json) and [scenario C](scenario-C.json) used the original simulated catalog. They are retained solely for comparing prototype behavior.
