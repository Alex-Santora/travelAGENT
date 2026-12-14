# travelAGENT implementation notes

## Request and data flow

Streamlit sends a natural-language request to FastAPI and renders progress from the running backend. The model interprets travel constraints or asks for essential missing details. It may request targeted web research during interpretation. It selects further tools from a Pydantic registry and receives structured results with evidence IDs. Independent lookups run in a bounded pool. Credentials, upstream error bodies and authentication headers stay outside the model conversation.

The production planner has no simulated catalog or flat automatic meal allowance. Sample prompts in `travel/scenarios.py` are CLI and integration test inputs. There is no scenario selector or fixed destination list.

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

The default backend uses the OpenAI SDK's Chat Completions interface against Groq with the Groq key. Groq gets native function definitions, tool call IDs and bounded results. The server chooses the model, strips redundant schema metadata and restores the validated trip on finish. A rate limit after inventory research can leave a partial schedule. A missing Groq key never triggers a paid OpenAI request. SerpApi can supply web results. Only the explicitly selected OpenAI provider uses Responses web search. Without those integrations the agent records missing web coverage and can continue with geography, places, ground routing and flights.

OctoTrip declined both one-way and return searches from this app with `client_not_allowed`. [Kiwi.com](https://www.kiwi.com/en/pages/mcp/) accepted stateless `search-flight` calls without a key. The MCP adapter accepts structured results only, checks the passenger breakdown, exact local dates and airports, segment durations, currency, price and seller URL. In paired live checks on December 13, 2026 for STN–DUB on January 21, 2027, FR203 returned USD 24 for one adult and USD 48 for two. FR31 returning on FR202 on January 26 returned USD 44 and USD 89 respectively. These comparisons support treating the returned amount as the whole party fare. The application never multiplies Kiwi's fare by headcount.

Round trips use a single offer ID and one cost line across two timed slices. The server rebuilds the slices from the selected ticket before schedule validation, preventing a repeated or missing slice in a model reply from changing the ticket. A missing combined result or an open-jaw itinerary triggers independent ticket searches. Each available leg is labeled separately and only verified charges enter the incomplete party subtotal. A trip subtotal is never presented as a through fare. Booking URLs stay outside the model context. Redacted UI checks retain public Kiwi short links and selected fields of the structured provider response. SerpApi can back up an empty or unavailable Kiwi flight search when configured. Duffel requires explicit selection.

## Complete air journeys

The backend reads Groq, OpenAI and SerpApi credentials from the local file when they are absent from the process environment. Other integrations require a development provider selection in the process environment. Supplying a Maps, OpenAI or Duffel credential alone never activates that provider. The UI launcher removes API keys and access tokens from its child environment.

The general model loop remains available for flight-only, rail, flexible or other requests. A fixed itinerary requesting flights and lodging for one or two named cities, two through ten nights, can use the native `assemble_journey` action in [travel/journey.py](travel/journey.py). The model interprets the request, selects flight slices and supplies an activity category and priority. Server-side lookups are identified separately from model calls. After a model limit following a successful flight lookup, the controller can use an explicit activity word from the request. Such a fallback is labeled as controller work. No prior flight quote is loaded from disk.

1. Reconcile exact labeled dates and budgets. Resolve the origin and each destination with Open-Meteo near the ticket airports. Reject geographically incompatible results. The selected airports come from a single model search. There is no exhaustive nearby-airport comparison.
2. Kiwi retains up to four lowest fares and a daytime alternative. For open-jaw trips the adapter searches independent tickets for each specified flight. One or more missing legs prevent complete assembly. Travel between cities requires actual endpoint and timing evidence. The parallel SerpApi web search provides operator leads, without treating a snippet as inventory.
3. Query [Google Hotels via SerpApi](https://serpapi.com/google-hotels-api) by city, coordinates, dates and occupancy with provider caching disabled. Reject properties outside 12 km, unpriced stays and stale results. Retain up to five total stay amounts, preferring totals including taxes when present. Compare up to two properties on a one-city trip and one per city on the two-city path. A seller may still have dormitory beds, availability restrictions or additional fees.
4. Photon remains available for ordinary place searches. For a time-constrained visit, SerpApi Google Maps results provide coordinates and structured weekly hours. Normalize days, split periods and overnight closing times. Skip unparsed periods and venues without usable hours. Search at most ten returned venues per city per query, retrying an empty or unavailable lookup once with a city-center query. [Open-Meteo](https://open-meteo.com/en/docs) supplies available daily forecasts. A precipitation probability of at least 60% during the stay demotes outdoor choices. Show uncertainty outside the forecast window.
5. Use actual OSRM driving routes from city center to airport, airport to property, property to each visit and back, then the reverse airport journeys. Proposed drive slots round up 125% of the routed duration and add 15 minutes. This is a planning allowance for pickup and traffic. No car is reserved. Fit a 90-minute visit between check-in and checkout, leaving time for both drives. The planner spaces checkout at least 15 minutes before the drive. Confirm early checkout, luggage storage, holiday hours and tickets.
6. Compare up to four schedules. The optimizer re-reads flight times, verifies coverage and endpoint continuity, checks occupancy, overlaps, regular hours and airport buffers, and recalculates costs. A missing activity, flight, night or airport leg raises an issue on this path. Unpriced items remain gaps. The existing general finish action can request up to three revisions. The assembled path screens replacements in the bounded candidate set and can return unresolved conflicts without three new model rounds.

## Trust and feasibility

Only evidence IDs issued by the server can supply prices or externally sourced items. The ledger applies occupancy and dated Frankfurter conversions where available, rounds each line to cents, then independently recalculates the subtotal from evidence. Flight and hotel quotes expire after five minutes or earlier supplier expiry. The [budget audit](travel/budget.py) keeps explicit traveler reserves outside published costs. A missing fare cannot be supplied by a reserve. The application uses partial or incomplete totals and never certifies feasibility. Inspect the exact coverage in [the checklist](docs/M2-checklist.md).

The default preflight allowance is 90 minutes and the postflight allowance is 60 minutes. Set `TRAVEL_AIRPORT_MINUTES` and `TRAVEL_ARRIVAL_MINUTES` in the backend environment to change them, within 60–360 minutes. The general scheduler has a one-hour minimum. A connection shorter than 30 minutes or requiring an airport change requires review. These are screening rules. They cannot certify airline-specific minimums or guarantee actual traffic.

The optimizer ranks by issue count and coverage, then cost, time or the sum of normalized cost and travel time. Transfers break balanced ties. Python enumerates a small candidate set instead of using CP-SAT. It does not prove global optimality or implement every convenience penalty. Price gaps prevent a definitive budget-fit statement.

## Operational limits

The backend defaults to 16 model rounds, 36 started lookup actions, at most five general web searches and three concurrent workers. `TRAVEL_MAX_ROUNDS` (1–40), `TRAVEL_MAX_CALLS` (1–36) and `TRAVEL_MAX_COMPLETION_TOKENS` (1–8192, default 1600 per hosted chat tool completion) are process settings. Multiple HTTP operations, retries and provider requests within one adapter action can incur separate charges. These controls do not enforce a dollar cap. Returned usage covers successful model calls only.

The backend retains five turns in process memory, summarizes three for Groq, and expires idle conversations after an hour. On revisions, it discards flight data and prunes old stays and research. It stores no booking, payment or account data. The verification tools save selected fields, source links, public short links and normalized results for the example requests. Do not use personal prompts for shared evidence.
