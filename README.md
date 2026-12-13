# travelAGENT

**M3 · Track A · Working prototype**

travelAGENT is a read-only AI trip planner. Describe a trip in Streamlit and revise it in the same chat. The FastAPI backend asks for missing essentials, calls travel and research tools, then returns a timed itinerary with sources, alternatives, a partial party cost, and any unresolved details. See [DESIGN.md](DESIGN.md) for the architecture, scheduling rules, and provider assumptions.

## Reviewer setup

Use PowerShell and Python 3.13. [Create a free Groq key](https://console.groq.com/keys) and keep it in the ignored `.env` file.

```powershell
git clone https://github.com/Alex-Santora/travelAGENT.git
Set-Location travelAGENT
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

Fill in only `GROQ_API_KEY=` and save. Then run the following in the same terminal.

```powershell
$env:TRAVEL_GROQ_ONLY="1"
.\.venv\Scripts\python serve.py
```

Open [travelAGENT](http://127.0.0.1:8501). Try “Search round-trip flights only from STN to DUB for two adults departing 2027-03-09 returning 2027-03-12. Use USD.” Choose future dates when repeating. Expand **travelAGENT research activity** and **Itemized costs**. At [backend health](http://127.0.0.1:8000/health), only `GROQ_API_KEY` should be true. Stop both services with Ctrl+C.

Groq hosts [openai/gpt-oss-20b](https://console.groq.com/docs/model/openai/gpt-oss-20b). The OpenAI Python SDK sends requests to Groq's compatible endpoint. No OpenAI account, flight key or local model is required. All visitors share [Groq's limits](https://console.groq.com/docs/rate-limits). Complex trips may pause for quota replenishment or return a partial plan.

## Live execution evidence

On December 13, 2026, a [Groq and Kiwi round-trip run](evidence/groq-kiwi-round-trip.json) through Streamlit and FastAPI found **USD 186 for two adults** from London Stansted to Dublin on March 16–19, 2027. Groq called `search_flights` with both dates. Kiwi returned 15 options. Streamlit displayed USD 186.00 for the selected Ryanair flights FR293 and FR294, with one charge. The trace includes the provider response excerpt, retrieval time and public seller link. Prices and links can change.

The [trip with a lodging request](evidence/groq-kiwi-with-stay.json) shows a USD 150 flight subtotal and explicit gaps for hotel prices and web research. The [unavailable-fare run](evidence/groq-kiwi-unavailable.json) shows the incomplete subtotal and empty ledger. All three runs used only the Groq key. The [evidence index](evidence/README.md) separately labels the older simulations and tests with scripted model calls.

## M2 comparison

The [original M2 proposal](docs/M2.pdf) described a single agent planning a three-to-five-day domestic round trip for one traveler. The current Streamlit and FastAPI app keeps the interpretation, research, validation, revision and evidence workflow. It also handles multiple adults and international requests.

| M2 proposal | Current implementation and reason |
| --- | --- |
| GPT-4.1 mini via OpenAI | Groq hosts GPT-OSS 20B with native tool calls so a reviewer can run the default app on a free Groq key. |
| SerpApi for flights and hotels | Kiwi's public MCP supplies dated party fares without a flight key. OctoTrip rejected this client. SerpApi and Duffel remain optional for lodging and flight searches. |
| Tavily, Google Routes and weather | Web research uses optional SerpApi or the OpenAI provider. Keyless geocoding, places and some ground routes are available. Transit and hours can remain unresolved. A weather forecast tool is still missing. |
| OR-Tools CP-SAT, allowances and up to three repairs | Python checks and ranks a bounded set of proposals, requests revisions and sums evidenced costs using Decimal. It leaves unpriced items unresolved. The M2 solver, fixed repair count and estimated allowances are outside the current implementation. |

## M3 rubric

| Criterion | Prototype evidence |
| --- | --- |
| M3.1 · Core functionality (20) | A natural-language request runs through clarification, provider lookups, schedule checks, and ranking. The chat supports follow-up revisions. |
| M3.2 · Component scope (15) | Compare the UI, API, model tool loop, travel inventory, scheduler, cost ledger and execution trace with [M2](docs/M2.pdf). |
| M3.3 · Execution evidence (25) | The UI shows research activity, sources and gaps. The [evidence index](evidence/README.md) distinguishes live traces, test doubles and historical simulations. |
| M3.4 · Engineering rigor (20) | Pydantic validates tool inputs. The agent bounds lookups and handles provider failures. Python checks schedule timing and computes costs from provider records. Tests cover call protocols, errors, scheduling, and missing prices. |
| M3.5 · Architecture alignment (10) | Streamlit, FastAPI, and the tool-calling loop carry over from the earlier design. Provider adapters replace the two-route simulation and estimated allowances, expanding coverage and making price gaps visible. The model layer now also supports validated JSON actions. |
| M3.6 · Documentation (10) | This README gives setup and inspection steps. [DESIGN.md](DESIGN.md) describes the implementation and tradeoffs. |

## MVP gaps and next steps

- **Coverage and cost.** Rail fares, local transit schedules, fees, and some flight or hotel prices can be missing. A partial subtotal under budget leaves affordability unresolved. Next, improve rail and transit sourcing and measure fare coverage across the demo trips.
- **Feasibility and search.** Opening hours, future timetables, and connection buffers can leave a schedule needing review. The planner ranks a limited set of candidates. Next, validate transfer windows and day-by-day timing against provider data on multi-city trips.
- **Reliability.** Provider quotas, timeouts, and model variability can interrupt research. Chat history lives in one backend process and expires after one idle hour. Next, capture repeatable live traces and track latency, successful lookups, and unresolved items across runs.

## Development

For separate development logs, use these two terminals instead.

```powershell
.\.venv\Scripts\python -m uvicorn travel.api:app --host 127.0.0.1 --port 8000
```

```powershell
.\.venv\Scripts\python -m streamlit run app.py --server.address 127.0.0.1
```

Open the [planner](http://127.0.0.1:8501). Try “Plan a trip from Boston to Tokyo for two adults, April 12–19, 2027, with a total budget of $5,000. Include flights, hotels, and sightseeing.” Open **travelAGENT research activity** and expand individual itinerary items to inspect the trace and sources. The [API explorer](http://127.0.0.1:8000/docs) also exposes `POST /plan`.

Run offline tests first. Then opt into network checks with Groq as the only configured provider key. Missing optional credentials produce skips.

```powershell
.\.venv\Scripts\python -m pytest -q
$env:TRAVEL_GROQ_ONLY="1"
$env:TRAVEL_LIVE_TESTS="1"
.\.venv\Scripts\python -m pytest tests/test_live.py -q -rs
Remove-Item Env:TRAVEL_LIVE_TESTS
```

## Flight searches and coverage

[Kiwi.com MCP](https://www.kiwi.com/en/pages/mcp/) supplies fresh adult fares in USD, exact flight times and seller links. The amount shown is the fare found at search time for the entire party. Confirm availability, baggage and fees with the seller. An outbound and return under one offer produce one ledger line. When only separate tickets are available, each has its own line. The combined fare stays unavailable. Missing prices produce **Flight price unavailable** and an incomplete subtotal. Start a new search to refresh prices.

Without additional keys the planner also has local airport data, geocoding, place search, some ground routing and exchange rates. Dated lodging, general web research and transit coverage can be missing. The itinerary reports unresolved costs and timing. Enable optional providers only if you intend to use their quotas.

To use optional integrations, unset the process override with `Remove-Item Env:TRAVEL_GROQ_ONLY`, add the desired backend credentials and restart the server.

| Backend setting | Purpose |
| --- | --- |
| `SERPAPI_API_KEY` | Web search and published hotel rates |
| `DUFFEL_ACCESS_TOKEN` | Live hotel inventory with Stays access when SerpApi is absent |
| `GOOGLE_MAPS_API_KEY` | Places and Routes |
| `TRAVEL_FLIGHT_PROVIDER=serpapi` or `duffel` | Explicitly use that provider's flight and airport tools with its key. Kiwi is the default even when other keys exist. |
| `TRAVEL_LLM_PROVIDER=openai` | Optional OpenAI model and web research using `OPENAI_API_KEY` |
| `TRAVEL_LLM_PROVIDER=ollama` | Optional local server with `OLLAMA_MODEL` |

## Verify the hosted path locally

Run these commands from the repository root after setting the Groq key. Use future dates. The second example intentionally goes beyond normal airline schedules. The checks use Streamlit AppTest and a temporary FastAPI server, isolate the Groq key, submit the chat and compare the tool request, fresh provider evidence, ledger and rendered fare. Output includes public Kiwi short links when available. It excludes credentials, session IDs and raw HTTP headers.

```powershell
.\.venv\Scripts\python -m tests.verify_ui STN DUB 2027-02-09 --back 2027-02-13 --adults 2 --output evidence/groq-return.json
.\.venv\Scripts\python -m tests.verify_ui JFK LAX 2031-06-21 --expect-unavailable --output evidence/groq-unavailable.json
.\.venv\Scripts\python -m tests.verify_ui STN DUB 2027-04-13 --back 2027-04-16 --with-stay --output evidence/groq-stay.json
```

Use new output filenames for repeat runs. Adding `--mock-model` replaces only the model's HTTP responses and still calls Kiwi. The saved [one-way](evidence/kiwi-ui-oneway-model-double.json), [round-trip](evidence/kiwi-ui-model-double.json) and [unavailable](evidence/kiwi-ui-unavailable-model-double.json) traces used that test option. They establish the UI and live provider behavior only. No saved response is loaded by the planner.

## Deploy on Render

1. Push the updated files, including `serve.py`, to your GitHub deployment branch. Keep `.env` private.
2. In the [Render dashboard](https://dashboard.render.com/), choose **New → Web Service**, connect `Alex-Santora/travelAGENT`, select that branch and use the repository root.
3. Choose Python 3, one instance and the free plan if available. Set the build command to `python -m pip install -r requirements.txt` and start command to `python serve.py`.
4. Add `GROQ_API_KEY` as a secret environment variable. Use the defaults for both providers. Leave OpenAI and all optional keys unset. Use `/_stcore/health` for the health check. Render supplies [the public port](https://render.com/docs/web-services#port-binding). The launcher binds Streamlit to it and keeps FastAPI on loopback.
5. Deploy and open the generated HTTPS URL in a private browser window. Submit the first test trip above in plain language. Confirm the itinerary and research activity show the same party fare, two flights, one charge and a Kiwi link. Test the distant date separately. A healthy web server alone does not establish Groq access.

This deployment shares a single process's session store. Restarts discard chat history. Free hosting may sleep between visits. Set usage limits at the provider before sharing widely.
