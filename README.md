# travelAGENT

**M3 · Track A · Working prototype**

travelAGENT is a read-only AI trip planner. Describe a trip in Streamlit and revise it in the same chat. The FastAPI backend asks for missing essentials, calls travel and research tools, then returns a timed itinerary with sources, alternatives, a partial party cost, and any unresolved details. See [DESIGN.md](DESIGN.md) for the architecture, scheduling rules, and provider assumptions.

## Reviewer setup

Use Python 3.13 in a fresh PowerShell terminal. The backend needs [a Groq key](https://console.groq.com/keys) and [a SerpApi key](https://serpapi.com/manage-api-key). Leave other provider credentials unset. From the existing checkout run

```powershell
Set-Location C:\travelAGENT
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

For a new checkout, first run `git clone https://github.com/Alex-Santora/travelAGENT.git C:\travelAGENT` from a machine where that directory does not yet exist. Use the local checkout for unpushed changes. Skip environment creation and installation if already set up.

Save `GROQ_API_KEY` and `SERPAPI_API_KEY` in the ignored `.env` file. Then launch both services.

```powershell
.\.venv\Scripts\python serve.py
```

Open [Streamlit](http://127.0.0.1:8501) and [FastAPI health](http://127.0.0.1:8000/health). Expect provider `groq`, model `openai/gpt-oss-20b` and two true configuration flags. Health checks presence only. Ctrl+C stops both services. The OpenAI Python SDK sends native tool definitions to Groq. No OpenAI account, local model or additional travel credential is needed.

## Try the full journey

Paste this into a new chat. Change the dates if they are no longer in the future. These planning allowances are example inputs, not market prices.

> Plan a round trip for one adult from Seattle (SEA) to San Francisco (SFO) departing 2027-03-02 returning 2027-03-05. Budget USD 2000. Include both flights, a hotel, city center airport access at both ends, car transfers and daily museum sightseeing where time permits. My planning allowances are USD 65 per person per day for food, USD 55 per ride, USD 40 per visit and USD 150 for contingency.

Inspect **travelAGENT research activity**, **Sources and search alternatives**, **Itemized costs** and **Unresolved trip details**. Use **New trip** and change the ceiling to `Budget USD 25` to exercise a conflict. The structured budget parser recognizes the allowance phrases above. Rides are per vehicle trip and visits are per traveler. With no specified allowance, missing charges stay unknown.

## Live execution evidence

These December 13, 2026 captures used the real chat input via Streamlit AppTest and a loopback Uvicorn server running FastAPI. The [M2 checklist and evaluation](docs/M2-checklist.md) records failures, denominators and limitations. Prices are USD search snapshots and may change.

| Request and trace | Published flight and lodging subtotal | With requested reserves | Result |
| --- | ---: | ---: | --- |
| [Seattle → San Francisco, March 2–5](evidence/evaluation/F1.json) | 214 + 251 = **465** | 1,395 | One return offer billed once, Casa Loma Hotel for three nights, eight routed drives, de Young Museum and Legion of Honor |
| [USD 25 conflict](evidence/evaluation/C1.json) | **464** | 1,544 | All four checked combinations exceeded the ceiling before reserves |
| [London → Lisbon → Madrid → London, March 9–15](evidence/review-lisbon-madrid.json) | 53 + 39 + 48 + 239 + 216 = **595** | 2,430 | Three separate tickets, including LIS–MAD on March 12, six timed museums, six nights and 18 routed drives |

**Price coverage.** The ledger uses Kiwi party prices and dated SerpApi Google Hotels stay totals. It never estimates airfare. Separate tickets retain separate charges. Unknown costs never become zero. The second subtotal adds only explicit planning reserves. Car fares, admissions, meals, baggage, special closures, room type and final seller fees or availability require confirmation. The March dates are outside the forecast window. No subtotal certifies full affordability.

**Coverage and limits.** The bounded air workflow supports one or two fixed destination cities, a return to the origin and a night in each city. Specify flights, lodging, car transfers and the activity type. For two cities, include the intercity flight and its date. The general tool loop handles other requests, including flight-only searches and chat revisions. Unavailable inventory, transit timetables, unsupported activities or model quotas can produce partial results. [Earlier executions and simulations](evidence/README.md) are labeled separately. No production code reads the evidence directory.

## Tests and reproduction

Run from the repo root. The offline suite uses synthetic fixtures and explicitly frozen snapshots. The audit command prints findings for all original scenarios including failures.

```powershell
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\python -m tests.audit_m2
```

Live checks consume both providers’ quotas. Groq limits are shared. If the daily token limit returns HTTP 429, wait for replenishment. Fresh searches can return different options or no inventory. Run these commands individually in a second PowerShell terminal.

```powershell
Set-Location C:\travelAGENT
$env:TRAVEL_LIVE_TESTS="1"
try { .\.venv\Scripts\python -m pytest tests/test_live.py -q -rs } finally { Remove-Item Env:TRAVEL_LIVE_TESTS }
$run = "evidence\live\$(Get-Date -Format yyyyMMdd-HHmmss)"
New-Item -ItemType Directory -Path $run -Force
.\.venv\Scripts\python -X utf8 -m tests.verify_journey domestic "$run\domestic.json"
.\.venv\Scripts\python -X utf8 -m tests.verify_journey conflict "$run\conflict.json"
.\.venv\Scripts\python -X utf8 -m tests.verify_journey lisbon-madrid "$run\cities.json"
```

Each verification launches a temporary local backend, checks the rendered metric and saves an exclusive new file before assertions so failed attempts remain inspectable. The optional full evaluation below runs the eight prospective and four conflicting requests and a no-tool comparison. Use a new directory for a fresh batch. Reusing a directory resumes matching requests. The full batch can consume dozens of SerpApi searches and tens of thousands of Groq tokens.

```powershell
.\.venv\Scripts\python -X utf8 -m tests.evaluate_m2 "$run\evaluation"
```

## M3 rubric

| Criterion | Prototype evidence |
| --- | --- |
| M3.1 · Core functionality (20) | A natural-language request runs through clarification, provider lookups, schedule checks, and ranking. The chat supports follow-up revisions. |
| M3.2 · Component scope (15) | Compare the UI, API, model tool loop, travel inventory, scheduler, cost ledger and execution trace with [M2](docs/M2.pdf). |
| M3.3 · Execution evidence (25) | The UI shows research activity, sources and gaps. The [evidence index](evidence/README.md) distinguishes live traces, test doubles and historical simulations. |
| M3.4 · Engineering rigor (20) | Pydantic validates tool inputs. The agent bounds lookups and handles provider failures. Python checks schedule timing and computes costs from provider records. Tests cover call protocols, errors, scheduling, and missing prices. |
| M3.5 · Architecture alignment (10) | Streamlit, FastAPI, and the tool-calling loop carry over from the earlier design. Provider adapters replace the two-route simulation and estimated allowances, expanding coverage and making price gaps visible. The model layer now also supports validated JSON actions. |
| M3.6 · Documentation (10) | This README gives setup and inspection steps. [DESIGN.md](DESIGN.md) describes the implementation and tradeoffs. |

## Development

For separate development logs, use these two terminals instead.

```powershell
.\.venv\Scripts\python -m uvicorn travel.api:app --host 127.0.0.1 --port 8000
```

```powershell
.\.venv\Scripts\python -m streamlit run app.py --server.address 127.0.0.1
```

The [API explorer](http://127.0.0.1:8000/docs) exposes `POST /plan` and `POST /plan/stream`. See [DESIGN.md](DESIGN.md) for scheduling, assumptions and limits.

## Deploy on Render

1. Push the updated files, including `serve.py`, to your GitHub deployment branch. Keep `.env` private.
2. In the [Render dashboard](https://dashboard.render.com/), choose **New → Web Service**, connect `Alex-Santora/travelAGENT`, select that branch and use the repository root.
3. Choose Python 3, one instance and the free plan if available. Set the build command to `python -m pip install -r requirements.txt` and start command to `python serve.py`.
4. Add `GROQ_API_KEY` and `SERPAPI_API_KEY` as secret environment variables. Leave other provider keys unset. Use `/_stcore/health` for the health check. Render supplies [the public port](https://render.com/docs/web-services#port-binding). The launcher binds Streamlit to it and keeps FastAPI on loopback.
5. Deploy and open the generated HTTPS URL in a private browser window. Submit the first test trip above in plain language. Confirm the itinerary and research activity show the same party fare, two flights, one charge and a Kiwi link. A healthy web server alone does not establish Groq access.

This deployment shares a single process's session store. Restarts discard chat history. Free hosting may sleep between visits. Set usage limits at the provider before sharing widely.
