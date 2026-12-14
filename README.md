# travelAGENT

**M5 final submission · Track A · Alexander Santora**

travelAGENT helps travelers plan a trip around dates, transport preferences, and a party budget. Describe the trip in chat, then ask for revisions in the same conversation. The planner researches available flights, dated lodging, transfers, venue hours, and weather. It returns a day-by-day itinerary with local times, alternatives, an itemized cost breakdown, and links to the underlying sources. A plan can be partial when a provider cannot supply a price or schedule.

## Launch locally

Use Python 3.13. The launch script starts Streamlit and the private FastAPI backend together. In PowerShell from the repository root:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

Set `GROQ_API_KEY` and `SERPAPI_API_KEY` in `.env`. For the OpenAI configuration used in M5, set `TRAVEL_LLM_PROVIDER=openai`, `OPENAI_API_KEY`, `OPENAI_MODEL=gpt-5.4-mini-2026-03-17`, `OPENAI_API_MODE=chat`, and `SERPAPI_API_KEY`. Kiwi flight search requires no key. Use your provider dashboards to check available quota.

```powershell
.\.venv\Scripts\python.exe serve.py
```

Open [the planner](http://127.0.0.1:8501). If either default port is occupied, set `TRAVEL_UI_PORT` and `TRAVEL_API_PORT` to unused ports before launching. On macOS or Linux, use `python3.13 -m venv .venv` and `.venv/bin/python` for the same install and launch commands. The local API explorer is at [127.0.0.1:8000/docs](http://127.0.0.1:8000/docs).

## Deploy on Render

In the Render dashboard, create a **Blueprint** from the repository and select [render.yaml](render.yaml). Enter the two provider keys when prompted. The Blueprint uses a free Python web service, a Streamlit health check, and one loopback FastAPI worker. After deployment, share the service's Render URL. Reviewers can use the site with the service owner's configured credentials and available quotas. The current submission includes the Blueprint for deployment from the owner’s account. [Blueprint setup and secrets](https://render.com/docs/blueprint-spec)

The Blueprint defaults to Groq. To use the M5 OpenAI model on Render, set the same OpenAI environment variables listed above in the service dashboard. The public app can take time to wake after a period of inactivity. [Render free web service behavior](https://render.com/docs/free)

## Try it

- Plan a round trip for one adult from Seattle (SEA) to San Francisco (SFO), departing 2027-03-02 and returning 2027-03-05. Budget USD 2,000. Include a hotel, airport access at both ends, car transfers, and museums.
- Plan one adult's trip from London to Lisbon and Madrid. Fly STN to LIS on 2027-03-09, LIS to MAD on 2027-03-12, and MAD to STN on 2027-03-15. Budget USD 3,000. Include hotels, car transfers, museum visits, and intercity research.
- Follow up with “Make the budget USD 700 and keep the dates.” Compare the priced subtotal, reserves, and unresolved details.

## How it works

Streamlit streams progress from FastAPI. A single model interprets the request and calls tools with validated inputs. Python builds and ranks sourced candidates, checks chronology, transfer buffers, lodging coverage, and venue hours, and recalculates party costs. Kiwi and SerpApi supply inventory and research. Open-Meteo and GeoNames resolve locations and forecasts, OSRM supplies routing, and Frankfurter supplies exchange rates when needed. Expand **travelAGENT research activity** to inspect model calls, controller lookups, and validation. [Architecture and operating limits](DESIGN.md)

## Test and reproduce

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The default test run uses mocks and recorded fixtures. The original cases are defined in [tests/evaluate_m2.py](tests/evaluate_m2.py). With the two keys for the OpenAI configuration set as above, run the original 12 prompts through the real Streamlit and FastAPI path and through the same model without tools. Use a new output directory for a new run. The live run consumes provider quota.

```powershell
$env:TRAVEL_LLM_PROVIDER = 'openai'
$env:OPENAI_MODEL = 'gpt-5.4-mini-2026-03-17'
$env:OPENAI_API_MODE = 'chat'
.\.venv\Scripts\python.exe -m tests.evaluate_m5 evidence/live/m5-reproduction
.\.venv\Scripts\python.exe -m tests.audit_m5 evidence/live/m5-reproduction
```

| Original evaluation | Historical run | M5 live run |
| --- | ---: | ---: |
| Successful itineraries | 4/8 | 7/8 |
| Budget conflicts established with provider-priced items | 2/4 | 4/4 |

The original run used Groq GPT-OSS 20B. The matched M5 comparison uses the OpenAI snapshot above for both arms. The standalone model produced 12 responses and identified all four conflicts from traveler allowances. It did not supply provider-backed flight and hotel prices or an independently verified schedule. Median time was 12.68 seconds for travelAGENT and 7.54 seconds for the standalone model across 12 requests each. [M5 results and methodology](docs/M5-evaluation.md) · [Raw evidence index](evidence/README.md) · [Milestone changes](docs/M5-iteration.md)

## Limits

- Published prices and weekly hours are snapshots. Availability, booking fees, taxes, exceptional closures, and room type can change. Ground fares, meals, baggage and admission are often unknown. Reserves are traveler-supplied estimates.
- Complete air assembly covers one or two city stays and two through ten nights. Other trips use the general planner, where rail, transit, children's fares, and booking confirmation may be unavailable. Airport buffers and driving times are planning estimates.
- The planner searches bounded inventory and can report a conflict for the retrieved candidates. It provides recommendations and source links. Each booking happens with the seller.
- Provider quotas and outages can interrupt a run. Conversation history is temporary and lives in the backend process.
