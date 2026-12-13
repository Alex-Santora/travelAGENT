# travelAGENT implementation notes

## Request and data flow

Streamlit sends a natural-language request to FastAPI and renders progress from the running backend. The model interprets travel constraints or asks for essential missing details. It may request targeted web research during interpretation. It selects further tools from a Pydantic registry and receives structured results with evidence IDs. Independent lookups run in a bounded pool. Credentials, upstream error bodies and authentication headers stay outside the model conversation.

The former corridor catalog, city enum, simulated services, flat meal allowances and Manhattan-distance schedule have been removed. Sample prompts in `travel/scenarios.py` are CLI and integration test inputs. The production planner has no scenario selection or destination list.

## Components

| File | Responsibility |
|---|---|
| `travel/request.py`, `travel/models.py` | Submission, constraints, tool arguments, evidence, slots and candidate schemas |
| `travel/llm.py` | Model endpoint negotiation, function-call correlation, validated text actions and repair |
| `travel/catalog.py`, `travel/kiwi.py`, `travel/fares.py` | Read-only providers, flight normalization, freshness checks, inventory, route and web data |
| `travel/agent.py` | Tool dispatch, attempt and concurrency limits, short-lived evidence, chat revisions and progress events |
| `travel/schedule.py`, `travel/optimize.py` | Provider flight times, time-zone conversion, operating hours, transfers, candidate ranking and monetary arithmetic |
| `travel/api.py`, `app.py`, `serve.py` | Private API, streaming transport, conversation UI and public service startup |

## Hosted model and provider decisions

The default backend uses the OpenAI SDK's Chat Completions interface against Groq with one server key. Groq gets native function definitions, tool call IDs and bounded results. The server chooses the model, strips redundant schema metadata and restores the validated trip on finish. A rate limit after inventory research can leave a partial schedule. A missing Groq key never triggers a paid OpenAI request. SerpApi can supply web results. Only the explicitly selected OpenAI provider uses Responses web search. Without those integrations the agent records missing web coverage and can continue with geography, places, ground routing and flights.

OctoTrip declined both one-way and return searches from this app with `client_not_allowed`. [Kiwi.com](https://www.kiwi.com/en/pages/mcp/) accepted stateless `search-flight` calls without a key. The MCP adapter accepts structured results only, checks the passenger breakdown, exact local dates and airports, segment durations, currency, price and seller URL. In paired live checks on December 13, 2026 for STN–DUB on January 21, 2027, FR203 returned USD 24 for one adult and USD 48 for two. FR31 returning on FR202 on January 26 returned USD 44 and USD 89 respectively. These comparisons support treating the returned amount as the whole party fare. The application never multiplies Kiwi's fare by headcount.

Round trips use a single offer ID and one cost line across two timed slices. The server rebuilds the slices from the selected ticket before schedule validation, preventing a repeated or missing slice in a model reply from changing the ticket. A missing combined result or an open-jaw itinerary triggers independent ticket searches. Each available leg is labeled separately and only verified charges enter the incomplete party subtotal. A trip subtotal is never presented as a through fare. Booking URLs stay outside the model context. Redacted UI checks retain public Kiwi short links and selected fields of the structured provider response. Existing SerpApi and Duffel adapters require explicit flight-provider selection.

Setting `TRAVEL_GROQ_ONLY=1` in the process environment loads only the Groq key from local configuration, removes other provider keys and uses the default hosted model and Kiwi. The agent omits unavailable web and lodging tools from the model's choices and reports the gaps. This keeps the reviewer setup reproducible even when the developer has enabled additional integrations.

## Trust and feasibility

Only server-issued evidence IDs can become externally sourced items. Rest and free time are traveler schedule proposals. Web results retain the provider's cited URL, retrieval date and a research excerpt. The schedule marks proposed times separately from provider flight times. The ledger reads money exclusively from provider records, scales per-traveler charges, and uses Decimal arithmetic and dated exchange rates. All trip totals are conservative partial totals. Unknown costs remain visible.

Candidate ranking prioritizes fewer validation issues and unresolved gaps. Among comparable proposals it compares known party costs, travel minutes and transfers, respecting the selected priority. For a requested daily itinerary, sparse days can be filled with geographically matched venues. Bounded route lookups connect successive nearby visits. The engine checks dates, party size, overlaps, opening periods, hotel timing, flight connections and the duration of routed legs. A one-hour airport planning buffer and 30-minute connection review threshold are screening heuristics. They do not certify airline-specific minimum connection times. An itinerary with an outstanding issue is displayed for review. Search covers a bounded set of proposals, so global optimality is unverified.

## Operational limits

A turn permits up to 36 actions and five web searches with three concurrent lookups. `TRAVEL_MAX_ROUNDS` defaults to 16. Flight prices are fetched anew on revisions. Within a turn they expire after five minutes or earlier at supplier expiry. Stay data can be reused for up to five minutes and other research for an hour. Up to five turns are retained in memory. The Groq request includes a shorter summary of the last three to conserve the shared token quota.

Missing credentials, empty inventory, rate limits, timeouts, invalid model output, ambiguous places and unavailable timetables can leave gaps. The system has no universal rail booking feed. It uses transit directions and sourced operator research. Web prices, optional charges and admission fees that cannot be mapped reliably to a structured monetary basis are excluded from the subtotal. Adult occupancy, available provider geography and supported travel dates constrain inventory access.
